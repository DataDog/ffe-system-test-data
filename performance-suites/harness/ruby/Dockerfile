# Benchmark image for the Ruby server Flags SDK (datadog gem + OpenFeature provider).
FROM ruby:3.3-bookworm

WORKDIR /bench
COPY Gemfile Gemfile.lock* ./
RUN bundle config set --local deployment false \
 && bundle install --jobs 4 \
 && bundle exec ruby -e 'require "datadog"; puts Datadog::VERSION::STRING'
COPY bench ./bench

ENV DD_FEATURE_FLAGS_CONFIGURATION_SOURCE=agentless \
    DD_SITE=datad0g.com \
    DD_SERVICE=ffe-perf-ruby \
    DD_TRACE_STARTUP_LOGS=false

ENTRYPOINT ["bundle", "exec", "ruby"]
