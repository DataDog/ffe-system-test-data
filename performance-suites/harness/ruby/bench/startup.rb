# frozen_string_literal: true

# One time-to-ready sample. The driver starts a new container (a new process) for each sample.
#
# Timer start: just before set_provider_and_wait (provider init).
# Timer stop: set_provider_and_wait returns (provider READY).
# The time to require the gems is reported apart, because an app pays it at boot anyway.

process_start_ns = Process.clock_gettime(Process::CLOCK_MONOTONIC, :nanosecond)
require_relative "common"
rss_before_require_kb = Bench.rss_kb

require "open_feature/sdk"
require "datadog"
require "datadog/open_feature/provider"
Bench.install_probes!
require_done_ns = Bench.now_ns
rss_after_require_kb = Bench.rss_kb

workflows = Bench.load_workflows(ENV.fetch("BENCH_WORKFLOWS", "/inputs/workflows.yaml"))

marks = Bench.start_provider!
rss_after_ready_kb = Bench.rss_kb
probe = Bench::Marks.snapshot

# Correctness: every workflow flag must return its expected variant in this process too.
client = OpenFeature::SDK.build_client
correctness = workflows.map do |wf|
  details = client.public_send(wf.fetch_details_method, flag_key: wf.key, default_value: wf.default_value,
    evaluation_context: wf.context)
  {
    flag: wf.key,
    expected_variant: wf.expected_variant,
    variant: details.variant,
    value: details.value,
    reason: details.reason,
    error_code: details.error_code,
    ok: details.variant == wf.expected_variant && details.value == wf.expected_value,
  }
end

def ms(from, to)
  return nil if from.nil? || to.nil?

  ((to - from) / 1_000_000.0).round(3)
end

init = marks[:init_start_ns]
Bench.emit(
  kind: "startup",
  sdk_version: Datadog::VERSION::STRING,
  openfeature_sdk_version: OpenFeature::SDK::VERSION,
  ruby_version: RUBY_DESCRIPTION,
  dd_env: ENV["DD_ENV"],
  require_ms: ms(process_start_ns, require_done_ns),
  time_to_ready_ms: ms(init, marks[:ready_ns]),
  ready_event_ms: ms(init, marks[:ready_event_ns]),
  request_start_ms: ms(init, probe[:request_start_ns]),
  download_done_ms: ms(init, probe[:download_done_ns]),
  envelope_parse_done_ms: ms(init, probe[:envelope_parse_done_ns]),
  parse_done_ms: ms(init, probe[:parse_done_ns]),
  http_status: probe[:http_status],
  wire_bytes: probe[:wire_bytes],
  decoded_bytes: probe[:decoded_bytes],
  content_encoding: probe[:content_encoding],
  compressed: !probe[:content_encoding].to_s.empty?,
  rss_before_require_kb: rss_before_require_kb,
  rss_after_require_kb: rss_after_require_kb,
  rss_after_ready_kb: rss_after_ready_kb,
  correctness: correctness,
)

OpenFeature::SDK.configuration.provider.shutdown rescue nil
exit!(0)
