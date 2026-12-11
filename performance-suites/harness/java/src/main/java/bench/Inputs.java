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

  /** One workflow flag with its matching and non-matching contexts. */
  public static final class Workflow {
    public final String id;
    public final String flagKey;
    public final Map<String, Object> matchingContext;
    public final String expectedVariant;
    public final Map<String, Object> nonMatchingContext;

    Workflow(
        String id,
        String flagKey,
        Map<String, Object> matchingContext,
        String expectedVariant,
        Map<String, Object> nonMatchingContext) {
      this.id = id;
      this.flagKey = flagKey;
      this.matchingContext = matchingContext;
      this.expectedVariant = expectedVariant;
      this.nonMatchingContext = nonMatchingContext;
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

  /** The UFC file for a profile: env UFC_FILE_<PROFILE>, else the generated file in the suite. */
  public static Path ufcFile(String profile) {
    String override = System.getenv("UFC_FILE_" + profile.toUpperCase());
    if (override != null) {
      return Path.of(override);
    }
    return suitesDir().resolve("generated").resolve(profile).resolve("ufc.json");
  }

  /** Reads the UFC and returns it wrapped as the JSON:API body that the CDN serves. */
  public static byte[] cdnBody(Path ufc) throws IOException {
    JsonNode root = JSON.readTree(Files.readAllBytes(ufc));
    if (root.has("data") && root.get("data").has("attributes")) {
      return JSON.writeValueAsBytes(root);
    }
    ObjectNode data = JSON.createObjectNode();
    data.put("type", "universal-flag-configuration");
    data.put("id", "1");
    data.set("attributes", root);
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

  @SuppressWarnings("unchecked")
  public static List<Workflow> workflows(String profile) throws IOException {
    Path file = suitesDir().resolve("workflows.yaml");
    Object root;
    try (InputStream in = Files.newInputStream(file)) {
      root = new Yaml(new SafeConstructor(new LoaderOptions())).load(in);
    }
    List<Object> entries;
    if (root instanceof Map && ((Map<String, Object>) root).get("workflows") != null) {
      Object w = ((Map<String, Object>) root).get("workflows");
      entries =
          w instanceof Map
              ? namedEntries((Map<String, Object>) w)
              : new ArrayList<>((List<Object>) w);
    } else if (root instanceof List) {
      entries = new ArrayList<>((List<Object>) root);
    } else {
      throw new IOException("Unexpected workflows.yaml layout");
    }
    List<Workflow> out = new ArrayList<>();
    for (Object e : entries) {
      Map<String, Object> m = (Map<String, Object>) e;
      String id = str(m, "id", "name", "workflow");
      String flagKey = flagKey(m, profile);
      Map<String, Object> match =
          context(first(m, "matching_context", "matching", "match", "context"));
      String expected =
          str(m, "expected_variant", "expected", "variant", "expected_variation");
      if (expected == null && first(m, "matching", "match") instanceof Map) {
        expected = str((Map<String, Object>) first(m, "matching", "match"), "expected_variant",
            "expected", "variant");
      }
      Map<String, Object> nonMatch =
          context(first(m, "non_matching_context", "non_matching", "no_match", "nonmatching"));
      out.add(new Workflow(id, flagKey, match, expected, nonMatch));
    }
    return out;
  }

  private static List<Object> namedEntries(Map<String, Object> byName) {
    List<Object> out = new ArrayList<>();
    for (Map.Entry<String, Object> e : byName.entrySet()) {
      @SuppressWarnings("unchecked")
      Map<String, Object> m = new LinkedHashMap<>((Map<String, Object>) e.getValue());
      m.putIfAbsent("id", e.getKey());
      out.add(m);
    }
    return out;
  }

  @SuppressWarnings("unchecked")
  private static String flagKey(Map<String, Object> m, String profile) {
    Object k = first(m, "flag_key", "flagKey", "flag", "key");
    if (k instanceof Map) {
      k = ((Map<String, Object>) k).get(profile);
    }
    if (k == null) {
      return null;
    }
    return k.toString().replace("{profile}", profile).replace("<profile>", profile);
  }

  @SuppressWarnings("unchecked")
  private static Map<String, Object> context(Object c) {
    if (!(c instanceof Map)) {
      return null;
    }
    Map<String, Object> m = (Map<String, Object>) c;
    // A context may hold its attributes inline or under "attributes".
    if (m.get("context") instanceof Map) {
      m = (Map<String, Object>) m.get("context");
    }
    Map<String, Object> out = new LinkedHashMap<>();
    for (Map.Entry<String, Object> e : m.entrySet()) {
      if (e.getKey().equals("attributes") && e.getValue() instanceof Map) {
        out.putAll((Map<String, Object>) e.getValue());
      } else if (!e.getKey().startsWith("expected")) {
        out.put(e.getKey(), e.getValue());
      }
    }
    return out;
  }

  private static Object first(Map<String, Object> m, String... keys) {
    for (String k : keys) {
      if (m.get(k) != null) {
        return m.get(k);
      }
    }
    return null;
  }

  private static String str(Map<String, Object> m, String... keys) {
    Object v = first(m, keys);
    return v == null ? null : v.toString();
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
