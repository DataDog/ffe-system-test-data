package bench;

import com.sun.net.httpserver.HttpServer;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.util.zip.GZIPOutputStream;

/**
 * Serves a generated UFC as the CDN does (JSON:API body, gzip, ETag), so that the SDK loads it
 * through its own agentless HTTP fetch and parse path.
 */
public final class LocalUfcServer implements AutoCloseable {
  private final HttpServer server;

  public LocalUfcServer(byte[] body) throws IOException {
    byte[] gzipped = gzip(body);
    server = HttpServer.create(new InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0);
    server.createContext(
        "/",
        exchange -> {
          String etag = "\"bench-" + body.length + "\"";
          exchange.getResponseHeaders().add("Content-Type", "application/vnd.api+json");
          exchange.getResponseHeaders().add("ETag", etag);
          if (etag.equals(exchange.getRequestHeaders().getFirst("If-None-Match"))) {
            exchange.sendResponseHeaders(304, -1);
            exchange.close();
            return;
          }
          String ae = exchange.getRequestHeaders().getFirst("Accept-Encoding");
          byte[] out = body;
          if (ae != null && ae.contains("gzip")) {
            exchange.getResponseHeaders().add("Content-Encoding", "gzip");
            out = gzipped;
          }
          exchange.sendResponseHeaders(200, out.length);
          try (OutputStream os = exchange.getResponseBody()) {
            os.write(out);
          }
        });
    server.start();
  }

  public String baseUrl() {
    return "http://127.0.0.1:" + server.getAddress().getPort();
  }

  private static byte[] gzip(byte[] in) throws IOException {
    ByteArrayOutputStream bos = new ByteArrayOutputStream();
    try (GZIPOutputStream gz = new GZIPOutputStream(bos)) {
      gz.write(in);
    }
    return bos.toByteArray();
  }

  @Override
  public void close() {
    server.stop(0);
  }
}
