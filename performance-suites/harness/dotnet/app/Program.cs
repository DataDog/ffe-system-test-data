// FFE .NET benchmark app. One process per run, started by run.sh in a pinned container.
//
//   startup <cases.json>   time from provider init to READY, RSS, config bytes on the wire, correctness
//   eval <cases.json>      per-call evaluation time and allocations for each workflow case
//   check <cases.json>     correctness only, for every case in the file
//   matrix <matrix.json> <out.json>  variant of each flag for each context, for semver_check.py
//
// cases.json is a list of {name, flag, type, context: {targetingKey, attributes}, expected_variant}.
// A case may give expected_value (the value as a string) instead of expected_variant, and a default_value.
// Each mode writes one JSON object to stdout on a line that starts with "RESULT ".
using System.Diagnostics;
using System.IO.Compression;
using System.Net;
using System.Text.Json;
using System.Text.Json.Nodes;
using Datadog.FeatureFlags.OpenFeature;
using OpenFeature;
using OpenFeature.Constant;
using OpenFeature.Model;

var mode = args.Length > 0 ? args[0] : "startup";
var casesPath = args.Length > 1 ? args[1] : "/bench/cases.json";
var cases = mode == "matrix" ? new List<Case>() : Case.Load(casesPath);

var processStart = Process.GetCurrentProcess().StartTime.ToUniversalTime();
var mainEntered = DateTime.UtcNow;

// Timer starts at provider init: construct the provider and wait for SetProviderAsync.
var initStart = Stopwatch.GetTimestamp();
var provider = new DatadogProvider();
await Api.Instance.SetProviderAsync(provider);
var initEnd = Stopwatch.GetTimestamp();

var client = Api.Instance.GetClient("ffe-bench");
var result = new JsonObject
{
    ["mode"] = mode,
    ["tracer_available"] = DatadogProvider.IsAvailable,
    ["provider_status"] = client.ProviderStatus.ToString(),
    ["time_to_ready_ms"] = Ms(initStart, initEnd),
    ["process_start_to_main_ms"] = (mainEntered - processStart).TotalMilliseconds,
    ["process_start_to_ready_ms"] = (DateTime.UtcNow - processStart).TotalMilliseconds,
};

var checks = new JsonArray();
var allPass = true;
foreach (var c in cases)
{
    var (variant, value, reason, error) = await c.Evaluate(client);
    // A variant case must evaluate without error. A value case (from fixtures) can expect a default value with an error.
    var pass = c.ExpectedVariant is not null ? error is null && variant == c.ExpectedVariant : value == c.ExpectedValue;
    allPass &= pass;
    checks.Add(new JsonObject
    {
        ["name"] = c.Name, ["flag"] = c.Flag, ["expected_variant"] = c.ExpectedVariant, ["expected_value"] = c.ExpectedValue,
        ["variant"] = variant, ["value"] = value, ["reason"] = reason, ["error"] = error, ["pass"] = pass,
    });
}
result["correctness"] = checks;
result["all_pass"] = allPass;

if (mode == "startup")
{
    result["rss_after_load_bytes"] = ReadRssBytes();
    result["managed_heap_bytes"] = GC.GetTotalMemory(forceFullCollection: false);
    result["config_wire"] = await MeasureConfigBytes();
}
else if (mode == "matrix")
{
    // {flags: [{key, type}], contexts: [{targetingKey, attributes}]} -> {flag: ["variant" | "" | "ERR:..."]}
    var doc = JsonNode.Parse(File.ReadAllText(casesPath))!;
    var contexts = doc["contexts"]!.AsArray().Select(c => Case.ToContext(c!)).ToList();
    var output = new JsonObject();
    foreach (var f in doc["flags"]!.AsArray())
    {
        var key = (string)f!["key"]!;
        var probe = new Case(key, key, (string)f["type"]!, EvaluationContext.Empty, null, null, null);
        var row = new JsonArray();
        foreach (var ctx in contexts)
        {
            var (variant, _, _, error) = await (probe with { Context = ctx }).Evaluate(client);
            row.Add(error is not null ? "ERR:" + error.Split(':')[0] : variant ?? "");
        }

        output[key] = row;
    }

    File.WriteAllText(args[2], output.ToJsonString());
    result["matrix_flags"] = output.Count;
    result["matrix_contexts"] = contexts.Count;
}
else if (mode == "eval")
{
    var warmup = EnvInt("BENCH_WARMUP_CALLS", 20_000);
    var samples = EnvInt("BENCH_SAMPLE_CALLS", 100_000);
    result["warmup_calls"] = warmup;
    result["sample_calls"] = samples;
    result["timer_overhead_ns"] = TimerOverheadNs();
    var evals = new JsonArray();
    foreach (var c in cases)
    {
        evals.Add(await c.Measure(client, warmup, samples));
    }

    result["evaluations"] = evals;
}

Console.WriteLine("RESULT " + result.ToJsonString());
await Api.Instance.ShutdownAsync();
return 0;

static double Ms(long start, long end) => (end - start) * 1000.0 / Stopwatch.Frequency;

static int EnvInt(string name, int fallback) =>
    int.TryParse(Environment.GetEnvironmentVariable(name), out var v) ? v : fallback;

static long ReadRssBytes()
{
    foreach (var line in File.ReadLines("/proc/self/status"))
    {
        if (line.StartsWith("VmRSS:"))
        {
            return long.Parse(line.Split(' ', StringSplitOptions.RemoveEmptyEntries)[1]) * 1024;
        }
    }

    return -1;
}

static double TimerOverheadNs()
{
    const int n = 1_000_000;
    var t0 = Stopwatch.GetTimestamp();
    long sink = 0;
    for (var i = 0; i < n; i++)
    {
        sink += Stopwatch.GetTimestamp();
    }

    var t1 = Stopwatch.GetTimestamp();
    GC.KeepAlive(sink);
    return (t1 - t0) * 1e9 / Stopwatch.Frequency / n;
}

// The SDK does not expose the size of its own download. After READY, fetch the same URL with the
// same headers the tracer sends (gzip, API key, dd_env) and count the compressed bytes.
static async Task<JsonObject> MeasureConfigBytes()
{
    var site = Environment.GetEnvironmentVariable("DD_SITE") ?? "datadoghq.com";
    var env = Environment.GetEnvironmentVariable("DD_ENV");
    var url = $"https://ufc-server.ff-cdn.{site}/api/v2/feature-flagging/config/rules-based/server";
    if (!string.IsNullOrEmpty(env))
    {
        url += "?dd_env=" + Uri.EscapeDataString(env);
    }

    try
    {
        using var http = new HttpClient(new SocketsHttpHandler { AutomaticDecompression = DecompressionMethods.None });
        using var req = new HttpRequestMessage(HttpMethod.Get, url);
        req.Headers.TryAddWithoutValidation("Accept-Encoding", "gzip");
        req.Headers.TryAddWithoutValidation("DD-API-KEY", Environment.GetEnvironmentVariable("DD_API_KEY"));
        req.Headers.TryAddWithoutValidation("x-datadog-tracing-enabled", "false");
        var t0 = Stopwatch.GetTimestamp();
        using var resp = await http.SendAsync(req);
        var body = await resp.Content.ReadAsByteArrayAsync();
        var t1 = Stopwatch.GetTimestamp();
        long decoded = body.Length;
        var encoding = string.Join(",", resp.Content.Headers.ContentEncoding);
        if (encoding.Contains("gzip"))
        {
            using var gz = new GZipStream(new MemoryStream(body), CompressionMode.Decompress);
            using var ms = new MemoryStream();
            gz.CopyTo(ms);
            decoded = ms.Length;
        }

        return new JsonObject
        {
            ["status"] = (int)resp.StatusCode, ["content_encoding"] = encoding,
            ["wire_bytes"] = body.Length, ["decoded_bytes"] = decoded, ["fetch_ms"] = Ms(t0, t1),
        };
    }
    catch (Exception ex)
    {
        return new JsonObject { ["error"] = ex.GetType().Name + ": " + ex.Message };
    }
}

internal sealed record Case(string Name, string Flag, string Type, EvaluationContext Context, string? ExpectedVariant, string? ExpectedValue, string? DefaultValue)
{
    public static List<Case> Load(string path)
    {
        var list = new List<Case>();
        foreach (var node in JsonNode.Parse(File.ReadAllText(path))!.AsArray())
        {
            list.Add(new Case((string)node!["name"]!, (string)node["flag"]!, (string)node["type"]!, ToContext(node["context"]!), (string?)node["expected_variant"], (string?)node["expected_value"], node["default_value"]?.ToString()));
        }

        return list;
    }

    public static EvaluationContext ToContext(JsonNode ctx)
    {
        var b = EvaluationContext.Builder().SetTargetingKey((string)ctx["targetingKey"]!);
        foreach (var (k, v) in ctx["attributes"]?.AsObject() ?? new JsonObject())
        {
            b.Set(k, ToValue(v));
        }

        return b.Build();
    }

    private static Value ToValue(JsonNode? v) => v switch
    {
        null => new Value(),
        JsonValue jv when jv.GetValueKind() == JsonValueKind.String => new Value((string)jv!),
        JsonValue jv when jv.GetValueKind() is JsonValueKind.True or JsonValueKind.False => new Value((bool)jv!),
        JsonValue jv => new Value((double)jv!),
        JsonArray a => new Value(a.Select(ToValue).ToList()),
        JsonObject o => new Value(new Structure(o.ToDictionary(p => p.Key, p => ToValue(p.Value)))),
        _ => new Value(v.ToJsonString()),
    };

    public async Task<(string? Variant, string? Value, string? Reason, string? Error)> Evaluate(FeatureClient client)
    {
        switch (Type)
        {
            case "BOOLEAN":
                var b = await client.GetBooleanDetailsAsync(Flag, DefaultValue is null ? false : bool.Parse(DefaultValue), Context);
                return (b.Variant, b.Value.ToString().ToLowerInvariant(), b.Reason, Err(b.ErrorType, b.ErrorMessage));
            case "STRING":
                var s = await client.GetStringDetailsAsync(Flag, DefaultValue ?? "__default__", Context);
                return (s.Variant, s.Value, s.Reason, Err(s.ErrorType, s.ErrorMessage));
            case "INTEGER":
                var i = await client.GetIntegerDetailsAsync(Flag, DefaultValue is null ? -1 : (int)double.Parse(DefaultValue), Context);
                return (i.Variant, i.Value.ToString(), i.Reason, Err(i.ErrorType, i.ErrorMessage));
            case "NUMERIC":
                var d = await client.GetDoubleDetailsAsync(Flag, DefaultValue is null ? -1 : double.Parse(DefaultValue), Context);
                return (d.Variant, d.Value.ToString("R"), d.Reason, Err(d.ErrorType, d.ErrorMessage));
            default:
                var o = await client.GetObjectDetailsAsync(Flag, new Value(), Context);
                return (o.Variant, "<json>", o.Reason, Err(o.ErrorType, o.ErrorMessage));
        }
    }

    private static string? Err(ErrorType t, string? msg) => t == ErrorType.None ? null : $"{t}: {msg}";

    // One evaluation through the OpenFeature client, as an application calls it. Tasks from the
    // Datadog provider complete synchronously, so the await does not leave the thread.
    private Task EvalOnce(FeatureClient client) => Type switch
    {
        "BOOLEAN" => client.GetBooleanValueAsync(Flag, false, Context),
        "STRING" => client.GetStringValueAsync(Flag, "__default__", Context),
        "INTEGER" => client.GetIntegerValueAsync(Flag, -1, Context),
        "NUMERIC" => client.GetDoubleValueAsync(Flag, -1, Context),
        _ => client.GetObjectValueAsync(Flag, new Value(), Context),
    };

    public async Task<JsonObject> Measure(FeatureClient client, int warmup, int samples)
    {
        for (var i = 0; i < warmup; i++)
        {
            await EvalOnce(client);
        }

        var ticks = new long[samples];
        GC.Collect();
        GC.WaitForPendingFinalizers();
        var gen0 = GC.CollectionCount(0);
        var allocBefore = GC.GetAllocatedBytesForCurrentThread();
        var threadId = Environment.CurrentManagedThreadId;
        var sameThread = true;
        var total0 = Stopwatch.GetTimestamp();
        for (var i = 0; i < samples; i++)
        {
            var t0 = Stopwatch.GetTimestamp();
            await EvalOnce(client);
            ticks[i] = Stopwatch.GetTimestamp() - t0;
        }

        var total1 = Stopwatch.GetTimestamp();
        sameThread &= threadId == Environment.CurrentManagedThreadId;
        var allocAfter = GC.GetAllocatedBytesForCurrentThread();

        Array.Sort(ticks);
        double Ns(double q) => ticks[Math.Min(samples - 1, (int)Math.Ceiling(q * samples) - 1)] * 1e9 / Stopwatch.Frequency;
        return new JsonObject
        {
            ["name"] = Name, ["flag"] = Flag,
            ["p50_ns"] = Ns(0.50), ["p90_ns"] = Ns(0.90), ["p99_ns"] = Ns(0.99), ["p999_ns"] = Ns(0.999),
            ["min_ns"] = ticks[0] * 1e9 / Stopwatch.Frequency, ["max_ns"] = ticks[^1] * 1e9 / Stopwatch.Frequency,
            ["mean_ns"] = (total1 - total0) * 1e9 / Stopwatch.Frequency / samples,
            ["alloc_bytes_per_call"] = (double)(allocAfter - allocBefore) / samples,
            ["alloc_measured_on_one_thread"] = sameThread,
            ["gen0_collections"] = GC.CollectionCount(0) - gen0,
        };
    }
}
