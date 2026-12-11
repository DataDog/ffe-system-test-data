# frozen_string_literal: true

# Evaluation time for the 6 workflow flags, through the OpenFeature client (the customer API).
#
# Exposure logging is set by the driver with DD_FEATURE_FLAGS_EXPOSURES_DATADOG_LOGGING_ENABLED,
# so each mode runs in its own process.

require_relative "common"
require "open_feature/sdk"
require "datadog"
require "datadog/open_feature/provider"
require "benchmark/ips"

SAMPLES = Integer(ENV.fetch("BENCH_SAMPLES", "100000"))
WARMUP_CALLS = Integer(ENV.fetch("BENCH_WARMUP_CALLS", "20000"))
IPS_TIME = Float(ENV.fetch("BENCH_IPS_TIME", "5"))
IPS_WARMUP = Float(ENV.fetch("BENCH_IPS_WARMUP", "2"))

workflows = Bench.load_workflows(ENV.fetch("BENCH_WORKFLOWS", "/inputs/workflows.yaml"))
marks = Bench.start_provider!
client = OpenFeature::SDK.build_client
exposures = Datadog.configuration.feature_flags.exposures_datadog_logging_enabled

def percentile(sorted, fraction)
  sorted[[(sorted.length * fraction).ceil - 1, 0].max]
end

def summary_us(samples_ns)
  sorted = samples_ns.sort
  to_us = ->(ns) { (ns / 1000.0).round(3) }
  {
    count: sorted.length,
    min_us: to_us.call(sorted.first),
    p50_us: to_us.call(percentile(sorted, 0.50)),
    p90_us: to_us.call(percentile(sorted, 0.90)),
    p99_us: to_us.call(percentile(sorted, 0.99)),
    p999_us: to_us.call(percentile(sorted, 0.999)),
    max_us: to_us.call(sorted.last),
    mean_us: to_us.call(sorted.sum / sorted.length.to_f),
  }
end

# Cost of the timer itself, so a reader can subtract it from per-call samples.
timer = Array.new(SAMPLES)
SAMPLES.times do |i|
  t0 = Bench.now_ns
  timer[i] = Bench.now_ns - t0
end
timer_overhead = summary_us(timer)

results = workflows.map do |wf|
  call = -> { client.public_send(wf.fetch_method, flag_key: wf.key, default_value: wf.default_value, evaluation_context: wf.context) }
  details = client.public_send(wf.fetch_details_method, flag_key: wf.key, default_value: wf.default_value,
    evaluation_context: wf.context)
  correct = details.variant == wf.expected_variant && details.value == wf.expected_value
  record = {
    flag: wf.key,
    expected_variant: wf.expected_variant,
    variant: details.variant,
    value: details.value,
    reason: details.reason,
    error_code: details.error_code,
    correct: correct,
  }
  # Correctness first: publish no timing for a workflow that returns the wrong variant.
  next record unless correct

  WARMUP_CALLS.times { call.call }

  ips_report = Benchmark.ips(quiet: true) do |x|
    x.config(time: IPS_TIME, warmup: IPS_WARMUP)
    x.report(wf.key) { call.call }
  end
  entry = ips_report.entries.first

  samples = Array.new(SAMPLES)
  gc_before = GC.count
  SAMPLES.times do |i|
    t0 = Bench.now_ns
    call.call
    samples[i] = Bench.now_ns - t0
  end
  gc_runs = GC.count - gc_before

  record.merge(
    ips: entry.ips.round(1),
    ips_sd: entry.ips_sd.round(1),
    ips_iterations: entry.iterations,
    ips_mean_us: (1_000_000.0 / entry.ips).round(3),
    samples: summary_us(samples),
    gc_runs_during_samples: gc_runs,
  )
end

Bench.emit(
  kind: "eval",
  sdk_version: Datadog::VERSION::STRING,
  openfeature_sdk_version: OpenFeature::SDK::VERSION,
  ruby_version: RUBY_DESCRIPTION,
  yjit: defined?(RubyVM::YJIT) && RubyVM::YJIT.enabled?,
  dd_env: ENV["DD_ENV"],
  exposure_logging: exposures,
  time_to_ready_ms: ((marks[:ready_ns] - marks[:init_start_ns]) / 1_000_000.0).round(3),
  rss_kb: Bench.rss_kb,
  samples_per_flag: SAMPLES,
  warmup_calls_per_flag: WARMUP_CALLS,
  ips_time_s: IPS_TIME,
  ips_warmup_s: IPS_WARMUP,
  timer_overhead: timer_overhead,
  workflows: results,
)

exit!(0)
