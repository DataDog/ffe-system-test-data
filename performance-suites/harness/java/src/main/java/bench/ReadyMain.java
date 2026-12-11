package bench;

import com.datadog.openfeature.Provider;
import com.datadog.openfeature.internal.ufc.UniversalFlagConfigParser;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import dev.openfeature.sdk.Client;
import dev.openfeature.sdk.OpenFeatureAPI;
import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.lang.management.ManagementFactory;
import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.TimeUnit;
import java.util.zip.GZIPInputStream;

/**
 * One time-to-ready run. A new JVM runs this once per run.
 *
 * <p>Timer: from just before {@code new Provider()} and {@code setProviderAndWait} to its return,
 * which is the OpenFeature READY state. The SDK reads DD_* settings from the environment.
 *
 * <p>Prints one line "RESULT {json}" on stdout.
 */
public final class ReadyMain {
  public static void main(String[] args) throws Exception {
    final long mainNanos = System.nanoTime();
    final long jvmUptimeAtMainMs = ManagementFactory.getRuntimeMXBean().getUptime();
    final String profile = System.getenv().getOrDefault("BENCH_PROFILE", "small");
    final String source = System.getenv().getOrDefault("BENCH_SOURCE", "staging");

    LocalUfcServer local = null;
    if (source.equals("local")) {
      local = new LocalUfcServer(Inputs.cdnBody(Inputs.ufcFile(profile)));
      System.setProperty("dd.feature.flags.configuration.source.agentless.base.url", local.baseUrl());
    }

    // ---- timed section ----
    final long t0 = System.nanoTime();
    final Provider provider = new Provider(new Provider.Options().initTimeout(60, TimeUnit.SECONDS));
    OpenFeatureAPI.getInstance().setProviderAndWait(provider);
    final long t1 = System.nanoTime();
    // ---- end of timed section ----

    final Client client = OpenFeatureAPI.getInstance().getClient();
    final long[] rss = rssKb();
    final Runtime rt = Runtime.getRuntime();
    final long heapUsed = rt.totalMemory() - rt.freeMemory();

    ObjectNode out = Inputs.JSON.createObjectNode();
    out.put("profile", profile);
    out.put("source", source);
    out.put("sdk_version", sdkVersion());
    out.put("java_version", System.getProperty("java.version"));
    out.put("available_processors", rt.availableProcessors());
    out.put("max_heap_bytes", rt.maxMemory());
    out.put("jvm_uptime_at_main_ms", jvmUptimeAtMainMs);
    out.put("main_to_init_ms", (t0 - mainNanos) / 1e6);
    out.put("ready_ms", (t1 - t0) / 1e6);
    long applied = MarkAppender.configAppliedNanos;
    if (applied != 0) {
      // Download, gzip decode and parse done; configuration handed to the evaluator.
      out.put("config_applied_ms", (applied - t0) / 1e6);
    }
    out.put("rss_kb_after_load", rss[0]);
    out.put("rss_hwm_kb", rss[1]);
    out.put("heap_used_bytes_after_load", heapUsed);

    // Correctness of the workflow flags with the configuration the provider loaded.
    byte[] body;
    try {
      body = fetchOnce(out, local);
    } catch (IOException e) {
      out.put("wire_error", e.toString());
      body = null;
    }
    if (body != null && Files.exists(Inputs.suitesDir().resolve("workflows.yaml"))) {
      JsonNode flags = Inputs.flags(body);
      out.put("ufc_flag_count", flags == null ? 0 : flags.size());
      List<Evaluations.Check> checks = Evaluations.check(client, flags, Inputs.workflows(profile));
      ArrayNode arr = out.putArray("correctness");
      for (Evaluations.Check c : checks) {
        arr.add(Inputs.JSON.valueToTree(c));
      }
    }

    System.out.println("RESULT " + Inputs.JSON.writeValueAsString(out));
    System.out.flush();
    if (local != null) {
      local.close();
    }
    // The SDK keeps polling and delivery threads; this run is over.
    Runtime.getRuntime().halt(0);
  }

  /**
   * After READY, fetches the same endpoint once more to record the bytes on the wire (gzip), the
   * decoded size, the time to last byte, and the parse time with the SDK parser. These values come
   * from a second request in the same JVM, not from the timed initialization.
   */
  private static byte[] fetchOnce(ObjectNode out, LocalUfcServer local)
      throws IOException, InterruptedException {
    URI uri;
    String apiKey = null;
    if (local != null) {
      uri = URI.create(local.baseUrl() + "/api/v2/feature-flagging/config/rules-based/server");
    } else {
      String site = System.getenv().getOrDefault("DD_SITE", "datadoghq.com");
      String env = System.getenv("DD_ENV");
      uri =
          URI.create(
              "https://ufc-server.ff-cdn."
                  + site
                  + "/api/v2/feature-flagging/config/rules-based/server"
                  + (env == null ? "" : "?dd_env=" + URLEncoder.encode(env, StandardCharsets.UTF_8)));
      apiKey = System.getenv("DD_API_KEY");
    }
    HttpClient http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(10)).build();
    HttpRequest.Builder req =
        HttpRequest.newBuilder(uri).timeout(Duration.ofSeconds(60)).header("Accept-Encoding", "gzip");
    if (apiKey != null) {
      req.header("DD-API-KEY", apiKey);
    }
    long s = System.nanoTime();
    HttpResponse<byte[]> resp = http.send(req.GET().build(), HttpResponse.BodyHandlers.ofByteArray());
    long e = System.nanoTime();
    out.put("wire_status", resp.statusCode());
    out.put("wire_ttlb_ms_second_request", (e - s) / 1e6);
    out.put("wire_bytes", resp.body().length);
    out.put("wire_content_encoding", resp.headers().firstValue("Content-Encoding").orElse("identity"));
    resp.headers().firstValue("Age").ifPresent(a -> out.put("wire_age_header", a));
    resp.headers().firstValue("X-Cache").ifPresent(a -> out.put("wire_x_cache", a));
    byte[] body = resp.body();
    if (resp.headers().firstValue("Content-Encoding").orElse("").contains("gzip")) {
      try (GZIPInputStream gz = new GZIPInputStream(new ByteArrayInputStream(body))) {
        body = gz.readAllBytes();
      }
    }
    out.put("decoded_bytes", body.length);
    long p0 = System.nanoTime();
    UniversalFlagConfigParser.parseJsonApi(body);
    out.put("parse_ms_second_parse", (System.nanoTime() - p0) / 1e6);
    if (resp.statusCode() != 200) {
      throw new IOException("HTTP " + resp.statusCode());
    }
    return body;
  }

  static long[] rssKb() {
    long rss = -1;
    long hwm = -1;
    try {
      for (String line : Files.readAllLines(Path.of("/proc/self/status"))) {
        if (line.startsWith("VmRSS:")) {
          rss = Long.parseLong(line.replaceAll("[^0-9]", ""));
        } else if (line.startsWith("VmHWM:")) {
          hwm = Long.parseLong(line.replaceAll("[^0-9]", ""));
        }
      }
    } catch (IOException | NumberFormatException ignored) {
      // Not on Linux.
    }
    return new long[] {rss, hwm};
  }

  static String sdkVersion() {
    try (var in = Provider.class.getResourceAsStream("/dd-openfeature.version")) {
      if (in != null) {
        return new String(in.readAllBytes(), StandardCharsets.UTF_8).trim();
      }
    } catch (IOException ignored) {
      // Fall through.
    }
    Package p = Provider.class.getPackage();
    return p == null ? "unknown" : String.valueOf(p.getImplementationVersion());
  }
}
