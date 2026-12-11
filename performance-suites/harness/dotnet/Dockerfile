# Runtime image for the FFE .NET benchmark: .NET 8 on Debian bookworm, tracer installed for
# automatic instrumentation. run.sh publishes the app on the host and copies it in.
FROM mcr.microsoft.com/dotnet/runtime:8.0-bookworm-slim

ARG TRACER_VERSION=3.60.0
ADD https://github.com/DataDog/dd-trace-dotnet/releases/download/v${TRACER_VERSION}/datadog-dotnet-apm_${TRACER_VERSION}_amd64.deb /tmp/tracer.deb
RUN dpkg -i /tmp/tracer.deb && rm /tmp/tracer.deb && /opt/datadog/createLogPath.sh

ENV CORECLR_ENABLE_PROFILING=1 \
    CORECLR_PROFILER={846F5F1C-F9AE-4B07-969E-05C26BC060D8} \
    CORECLR_PROFILER_PATH=/opt/datadog/Datadog.Trace.ClrProfiler.Native.so \
    DD_DOTNET_TRACER_HOME=/opt/datadog \
    DD_SERVICE=ffe-bench-dotnet \
    DD_FEATURE_FLAGS_CONFIGURATION_SOURCE=agentless \
    DD_SITE=datad0g.com \
    DOTNET_TieredPGO=1

COPY publish/ /app/
WORKDIR /app
ENTRYPOINT ["dotnet", "/app/FfeBench.dll"]
