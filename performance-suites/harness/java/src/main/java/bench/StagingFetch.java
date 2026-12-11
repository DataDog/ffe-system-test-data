package bench;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.zip.GZIPInputStream;

/** Reads the decoded server UFC body from the staging CDN, for flag types and correctness. */
final class StagingFetch {
  private StagingFetch() {}

  static byte[] body() throws IOException, InterruptedException {
    String site = System.getenv().getOrDefault("DD_SITE", "datadoghq.com");
    String env = System.getProperty("dd.env", System.getenv("DD_ENV"));
    URI uri =
        URI.create(
            "https://ufc-server.ff-cdn." + site + "/api/v2/feature-flagging/config/rules-based/server"
                + (env == null ? "" : "?dd_env=" + URLEncoder.encode(env, StandardCharsets.UTF_8)));
    HttpRequest.Builder req =
        HttpRequest.newBuilder(uri).timeout(Duration.ofSeconds(60)).header("Accept-Encoding", "gzip");
    String key = System.getenv("DD_API_KEY");
    if (key != null) {
      req.header("DD-API-KEY", key);
    }
    HttpResponse<byte[]> resp =
        HttpClient.newHttpClient().send(req.GET().build(), HttpResponse.BodyHandlers.ofByteArray());
    if (resp.statusCode() != 200) {
      throw new IOException("Staging CDN returned HTTP " + resp.statusCode());
    }
    byte[] body = resp.body();
    if (resp.headers().firstValue("Content-Encoding").orElse("").contains("gzip")) {
      try (GZIPInputStream gz = new GZIPInputStream(new ByteArrayInputStream(body))) {
        body = gz.readAllBytes();
      }
    }
    return body;
  }
}
