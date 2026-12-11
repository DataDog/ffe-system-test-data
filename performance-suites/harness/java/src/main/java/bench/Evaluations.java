package bench;

import com.fasterxml.jackson.databind.JsonNode;
import dev.openfeature.sdk.Client;
import dev.openfeature.sdk.EvaluationContext;
import dev.openfeature.sdk.FlagEvaluationDetails;
import dev.openfeature.sdk.MutableStructure;
import dev.openfeature.sdk.Value;
import java.util.ArrayList;
import java.util.List;
import java.util.Objects;

/** Typed flag evaluation and the correctness check of the workflow flags. */
public final class Evaluations {
  static final String STRING_DEFAULT = "__bench_default__";
  static final int INTEGER_DEFAULT = -987654;
  static final double DOUBLE_DEFAULT = -987654.5;

  private Evaluations() {}

  /** One evaluation through the public OpenFeature client, as an application calls it. */
  public interface Call {
    FlagEvaluationDetails<?> evaluate(Client client, EvaluationContext ctx);
  }

  public static Call call(String flagKey, String variationType) {
    switch (variationType == null ? "" : variationType.toUpperCase()) {
      case "BOOLEAN":
        return (c, ctx) -> c.getBooleanDetails(flagKey, false, ctx);
      case "STRING":
        return (c, ctx) -> c.getStringDetails(flagKey, STRING_DEFAULT, ctx);
      case "INTEGER":
        return (c, ctx) -> c.getIntegerDetails(flagKey, INTEGER_DEFAULT, ctx);
      case "NUMERIC":
        return (c, ctx) -> c.getDoubleDetails(flagKey, DOUBLE_DEFAULT, ctx);
      case "JSON":
        Value def = new Value(new MutableStructure());
        return (c, ctx) -> c.getObjectDetails(flagKey, def, ctx);
      default:
        throw new IllegalArgumentException(
            "Unknown variationType " + variationType + " for flag " + flagKey);
    }
  }

  static boolean isDefault(FlagEvaluationDetails<?> d) {
    Object v = d.getValue();
    return d.getVariant() == null
        || Objects.equals(v, STRING_DEFAULT)
        || Objects.equals(v, INTEGER_DEFAULT)
        || Objects.equals(v, DOUBLE_DEFAULT);
  }

  /** The result of the correctness check of one workflow. */
  public static final class Check {
    public final String workflow;
    public final String flagKey;
    public final String expectedVariant;
    public final String matchingVariant;
    public final String matchingReason;
    public final String matchingError;
    public final String nonMatchingVariant;
    public final boolean pass;
    public final String detail;

    Check(
        Inputs.Workflow w,
        FlagEvaluationDetails<?> match,
        FlagEvaluationDetails<?> nonMatch,
        boolean pass,
        String detail) {
      this.workflow = w.id;
      this.flagKey = w.flagKey;
      this.expectedVariant = w.expectedVariant;
      this.matchingVariant = match == null ? null : match.getVariant();
      this.matchingReason = match == null ? null : match.getReason();
      this.matchingError =
          match == null || match.getErrorCode() == null ? null : match.getErrorCode().name();
      this.nonMatchingVariant = nonMatch == null ? null : nonMatch.getVariant();
      this.pass = pass;
      this.detail = detail;
    }
  }

  public static List<Check> check(Client client, JsonNode ufcFlags, List<Inputs.Workflow> wfs) {
    List<Check> out = new ArrayList<>();
    for (Inputs.Workflow w : wfs) {
      JsonNode flag = ufcFlags == null ? null : ufcFlags.get(w.flagKey);
      if (flag == null) {
        out.add(new Check(w, null, null, false, "flag not in UFC"));
        continue;
      }
      Call call = call(w.flagKey, flag.path("variationType").asText());
      FlagEvaluationDetails<?> m = call.evaluate(client, Inputs.evaluationContext(w.matchingContext));
      FlagEvaluationDetails<?> n =
          w.nonMatchingContext == null
              ? null
              : call.evaluate(client, Inputs.evaluationContext(w.nonMatchingContext));
      boolean matchOk = m.getErrorCode() == null && Objects.equals(m.getVariant(), w.expectedVariant);
      boolean nonMatchOk = n == null || (n.getErrorCode() == null && isDefault(n));
      String detail =
          matchOk && nonMatchOk
              ? "ok"
              : (!matchOk
                  ? "matching context returned variant=" + m.getVariant() + " error=" + m.getErrorCode()
                  : "non-matching context returned variant=" + n.getVariant());
      out.add(new Check(w, m, n, matchOk && nonMatchOk, detail));
    }
    return out;
  }
}
