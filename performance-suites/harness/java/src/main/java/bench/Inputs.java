package bench;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import dev.openfeature.sdk.EvaluationContext;
import dev.openfeature.sdk.MutableContext;
import dev.openfeature.sdk.MutableStructure;
import dev.openfeature.sdk.Structure;
import dev.openfeature.sdk.Value;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.yaml.snakeyaml.LoaderOptions;
import org.yaml.snakeyaml.Yaml;
import org.yaml.snakeyaml.constructor.SafeConstructor;

/** Loads the shared benchmark inputs: workflows.yaml and the per-profile UFC. */
public final class Inputs {
  static final ObjectMapper JSON = new ObjectMapper();

  private Inputs() {}

  /** One workflow flag of workflows.yaml with its matching and non-matching contexts. */
  public static final class Workflow {
    public final String id;
    public final String flagKey;
    public final String valueType;
    public final String defaultVariantKey;
    public final Map<String, Object> matchingContext;
    public final String expectedVariant;
    public final Map<String, Object> nonMatchingContext;
    public final String nonMatchingVariant;

    Workflow(Map<String, Object> flag) {
      this.flagKey = (String) flag.get("key");
      this.id = this.flagKey;
      this.valueType = (String) flag.get("value_type");
      this.defaultVariantKey = str(flag.get("default_variant_key"));
      Map<String, Object> c = map(flag.get("contexts"));
      this.matchingContext = context(map(c.get("matching")));
      this.expectedVariant = str(c.get("matching_variant"));
      this.nonMatchingContext = c.get("non_matching") == null ? null : context(map(c.get("non_matching")));
      this.nonMatchingVariant = str(c.get("non_matching_variant"));
    }
  }

  /** Root of the performance-suites folder: env PERF_SUITES_DIR, else /perf-suites. */
  public static Path suitesDir() {
    String dir = System.getenv("PERF_SUITES_DIR");
    if (dir == null) {
      dir = System.getProperty("perf.suites.dir", "/perf-suites");
    }
    return Path.of(dir);
  }

  /** The generated UFC of a profile: ufc/<profile>.json, else build/<profile>.ufc.json. */
  public static Path ufcFile(String profile) {
    Path committed = suitesDir().resolve("ufc").resolve(profile + ".json");
    return Files.exists(committed) ? committed : suitesDir().resolve("build").resolve(profile + ".ufc.json");
  }

  /**
   * Builds the body the CDN serves for a benchmark environment: the profile flags plus the
   * workflow flags (apply.py writes both to each environment), wrapped as JSON:API.
   */
  public static byte[] localCdnBody(String profile) throws IOException {
    ObjectNode ufc = (ObjectNode) JSON.readTree(Files.readAllBytes(ufcFile(profile)));
    Path wf = suitesDir().resolve("ufc").resolve("workflows.json");
    if (Files.exists(wf)) {
      ObjectNode flags = (ObjectNode) ufc.get("flags");
      JSON.readTree(Files.readAllBytes(wf)).get("flags").fields()
          .forEachRemaining(e -> flags.set(e.getKey(), e.getValue()));
    }
    ObjectNode data = JSON.createObjectNode();
    data.put("type", "universal-flag-configuration");
    data.put("id", "bench-" + profile);
    data.set("attributes", ufc);
    ObjectNode body = JSON.createObjectNode();
    body.set("data", data);
    return JSON.writeValueAsBytes(body);
  }

  /** Returns the UFC "flags" object of a raw or JSON:API UFC body. */
  public static JsonNode flags(byte[] body) throws IOException {
    JsonNode root = JSON.readTree(body);
    if (root.has("data")) {
      root = root.get("data").get("attributes");
    }
    return root.get("flags");
  }

  /** The workflow flags of workflows.yaml. The same flags are in every profile. */
  @SuppressWarnings("unchecked")
  public static List<Workflow> workflows(String profile) throws IOException {
    Map<String, Object> root;
    try (InputStream in = Files.newInputStream(suitesDir().resolve("workflows.yaml"))) {
      root = new Yaml(new SafeConstructor(new LoaderOptions())).load(in);
    }
    List<Workflow> out = new ArrayList<>();
    for (Object f : (List<Object>) root.get("flags")) {
      out.add(new Workflow((Map<String, Object>) f));
    }
    return out;
  }

  @SuppressWarnings("unchecked")
  private static Map<String, Object> map(Object o) {
    return o instanceof Map ? (Map<String, Object>) o : new LinkedHashMap<>();
  }

  private static String str(Object o) {
    return o == null ? null : o.toString();
  }

  /** Flattens {targetingKey, attributes: {...}} into one attribute map. */
  private static Map<String, Object> context(Map<String, Object> c) {
    Map<String, Object> out = new LinkedHashMap<>();
    for (Map.Entry<String, Object> e : c.entrySet()) {
      if (e.getKey().equals("attributes")) {
        out.putAll(map(e.getValue()));
      } else {
        out.put(e.getKey(), e.getValue());
      }
    }
    return out;
  }

  /** Builds an OpenFeature context. "targetingKey" (or "targeting_key") is the subject key. */
  public static EvaluationContext evaluationContext(Map<String, Object> attrs) {
    String targetingKey = null;
    Map<String, Value> values = new LinkedHashMap<>();
    for (Map.Entry<String, Object> e : attrs.entrySet()) {
      String k = e.getKey();
      if (k.equals("targetingKey") || k.equals("targeting_key") || k.equals("subject_key")) {
        targetingKey = String.valueOf(e.getValue());
      } else {
        values.put(k, toValue(e.getValue()));
      }
    }
    return new MutableContext(targetingKey, values);
  }

  @SuppressWarnings("unchecked")
  private static Value toValue(Object o) {
    if (o == null) {
      return new Value();
    }
    if (o instanceof Boolean) {
      return new Value((Boolean) o);
    }
    if (o instanceof Integer || o instanceof Long) {
      long l = ((Number) o).longValue();
      return l == (int) l ? new Value((int) l) : new Value((double) l);
    }
    if (o instanceof Number) {
      return new Value(((Number) o).doubleValue());
    }
    if (o instanceof List) {
      List<Value> list = new ArrayList<>();
      for (Object x : (List<Object>) o) {
        list.add(toValue(x));
      }
      return new Value(list);
    }
    if (o instanceof Map) {
      Map<String, Value> map = new LinkedHashMap<>();
      for (Map.Entry<String, Object> e : ((Map<String, Object>) o).entrySet()) {
        map.put(e.getKey(), toValue(e.getValue()));
      }
      Structure s = new MutableStructure(map);
      return new Value(s);
    }
    return new Value(o.toString());
  }

  static String utf8(byte[] b) {
    return new String(b, StandardCharsets.UTF_8);
  }
}
