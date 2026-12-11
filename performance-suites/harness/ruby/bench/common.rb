# frozen_string_literal: true

# Shared code for the Ruby Flags SDK benchmarks.
#
# The probes below wrap SDK methods with Module#prepend. They only record clock times and sizes;
# they do not change SDK behavior. They let the harness mark "config download done" and
# "config parse done", which the SDK does not expose as public events.

require "json"
require "yaml"

module Bench
  def self.now_ns
    Process.clock_gettime(Process::CLOCK_MONOTONIC, :nanosecond)
  end

  def self.rss_kb
    File.read("/proc/self/status")[/^VmRSS:\s+(\d+)\s+kB/, 1].to_i
  end

  def self.emit(record)
    $stdout.puts(JSON.generate(record))
    $stdout.flush
  end

  # Clock marks for the first configuration poll. Only the first 200 response counts.
  module Marks
    @data = {}
    @mutex = Mutex.new

    class << self
      def set_once(key, value)
        @mutex.synchronize { @data[key] = value unless @data.key?(key) }
      end

      def snapshot
        @mutex.synchronize { @data.dup }
      end
    end
  end

  module TransportProbe
    def get(etag)
      Marks.set_once(:request_start_ns, Bench.now_ns)
      response = super
      if response.status == 200
        Marks.set_once(:download_done_ns, Bench.now_ns)
        Marks.set_once(:decoded_bytes, response.body.to_s.bytesize)
      end
      response
    end

    private

    # Called only for HTTP 200. The SDK sets Accept-Encoding itself, so Net::HTTP does not
    # decompress, and response.body is the payload as it came on the wire.
    def response_body(response)
      Marks.set_once(:http_status, response.code.to_i)
      Marks.set_once(:wire_bytes, response.body.to_s.bytesize)
      Marks.set_once(:content_encoding, response["Content-Encoding"].to_s)
      Marks.set_once(:content_length_header, response["Content-Length"]&.to_i)
      super
    end
  end

  module ConfigurationSourceProbe
    private

    # Parser.parse (JSON envelope) and @apply (native UFC parse in libdatadog) both run here.
    def apply_configuration(response)
      Marks.set_once(:parse_start_ns, Bench.now_ns)
      result = super
      Marks.set_once(:parse_done_ns, Bench.now_ns)
      result
    end
  end

  module ParserProbe
    def parse(body)
      result = super
      Marks.set_once(:envelope_parse_done_ns, Bench.now_ns)
      result
    end
  end

  def self.install_probes!
    Datadog::OpenFeature::Agentless::Transport.prepend(TransportProbe)
    Datadog::OpenFeature::Agentless::ConfigurationSource.prepend(ConfigurationSourceProbe)
    Datadog::OpenFeature::Agentless::Parser.singleton_class.prepend(ParserProbe)
  end

  # Workflow flags and their contexts, from performance-suites/workflows.yaml.
  Workflow = Struct.new(:key, :value_type, :variants, :context, :expected_variant, keyword_init: true) do
    def expected_value
      raw = variants.fetch(expected_variant)
      (value_type == "BOOLEAN") ? (raw == "true") : raw
    end

    def default_value
      (value_type == "BOOLEAN") ? false : "__bench_default__"
    end

    def fetch_method
      (value_type == "BOOLEAN") ? :fetch_boolean_value : :fetch_string_value
    end

    def fetch_details_method
      (value_type == "BOOLEAN") ? :fetch_boolean_details : :fetch_string_details
    end
  end

  def self.load_workflows(path)
    doc = YAML.safe_load_file(path)
    doc.fetch("flags").map do |flag|
      contexts = flag.fetch("contexts")
      matching = contexts.fetch("matching")
      attributes = (matching["attributes"] || {}).transform_keys(&:to_sym)
      context = ::OpenFeature::SDK::EvaluationContext.new(
        targeting_key: matching.fetch("targetingKey"), **attributes,
      )
      Workflow.new(
        key: flag.fetch("key"),
        value_type: flag.fetch("value_type"),
        variants: flag.fetch("variants"),
        context: context,
        expected_variant: contexts.fetch("matching_variant"),
      )
    end
  end

  # Starts the provider and blocks until READY. Returns clock marks in ns.
  def self.start_provider!
    marks = {}
    ready_event_ns = nil
    ::OpenFeature::SDK.configure do |config|
      config.add_handler(::OpenFeature::SDK::ProviderEvent::PROVIDER_READY, ->(_details) { ready_event_ns ||= now_ns })
    end
    marks[:init_start_ns] = now_ns
    ::OpenFeature::SDK.configure do |config|
      config.set_provider_and_wait(Datadog::OpenFeature::Provider.new)
    end
    marks[:ready_ns] = now_ns
    marks[:ready_event_ns] = ready_event_ns
    marks
  end
end
