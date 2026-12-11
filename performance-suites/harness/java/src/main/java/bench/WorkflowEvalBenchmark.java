package bench;

import com.datadog.openfeature.Provider;
import com.fasterxml.jackson.databind.JsonNode;
import dev.openfeature.sdk.Client;
import dev.openfeature.sdk.EvaluationContext;
import dev.openfeature.sdk.OpenFeatureAPI;
import java.util.List;
import java.util.concurrent.TimeUnit;
import org.openjdk.jmh.annotations.Benchmark;
import org.openjdk.jmh.annotations.BenchmarkMode;
import org.openjdk.jmh.annotations.Fork;
import org.openjdk.jmh.annotations.Level;
import org.openjdk.jmh.annotations.Measurement;
import org.openjdk.jmh.annotations.Mode;
import org.openjdk.jmh.annotations.OutputTimeUnit;
import org.openjdk.jmh.annotations.Param;
import org.openjdk.jmh.annotations.Scope;
import org.openjdk.jmh.annotations.Setup;
import org.openjdk.jmh.annotations.State;
import org.openjdk.jmh.annotations.TearDown;
import org.openjdk.jmh.annotations.Warmup;

/**
 * Time per evaluation of one workflow flag through the public OpenFeature client, with the
 * provider's hooks (exposure, evaluation counts, metrics) as an application gets them.
 *
 * <p>The provider loads the profile's configuration through its agentless HTTP path: from the
 * staging CDN, or from the generated UFC served on loopback in the CDN format. Before timing,
 * the setup checks that the flag returns its expected variant; a mismatch fails the benchmark, so
 * no number is published for it.
 */
@BenchmarkMode(Mode.SampleTime)
@OutputTimeUnit(TimeUnit.NANOSECONDS)
@Fork(2)
@Warmup(iterations = 3)
@Measurement(iterations = 5)
@State(Scope.Benchmark)
public class WorkflowEvalBenchmark {

  @Param({"small", "large"})
  public String profile;

  /** Workflow ids from workflows.yaml; the run script passes the real list with -p. */
  @Param({"percentage-rollout"})
  public String workflow;

  /** on: exposures sent to Datadog (SDK default); off: DD_FEATURE_FLAGS_EXPOSURES_DATADOG_LOGGING_ENABLED=false. */
  @Param({"on", "off"})
  public String exposure;

  /** local: generated UFC served on loopback; staging: the staging CDN (needs DD_API_KEY). */
  @Param({"local"})
  public String source;

  private LocalUfcServer server;
  private Client client;
  private EvaluationContext ctx;
  private Evaluations.Call call;

  @Setup(Level.Trial)
  public void setUp() throws Exception {
    System.setProperty("dd.feature.flags.configuration.source", "agentless");
    System.setProperty("dd.feature.flags.exposures.datadog.logging.enabled", exposure.equals("on") ? "true" : "false");
    // One fetch at start; no re-polls during the measurement.
    System.setProperty("dd.feature.flags.configuration.source.agentless.poll.interval.seconds", "3600");
    System.setProperty("dd.env", "bench-" + profile);

    byte[] body;
    if (source.equals("local")) {
      body = Inputs.cdnBody(Inputs.ufcFile(profile));
      server = new LocalUfcServer(body);
      System.setProperty("dd.feature.flags.configuration.source.agentless.base.url", server.baseUrl());
    } else if (source.equals("staging")) {
      body = null;
    } else {
      throw new IllegalArgumentException("source must be local or staging");
    }

    OpenFeatureAPI.getInstance()
        .setProviderAndWait(new Provider(new Provider.Options().initTimeout(60, TimeUnit.SECONDS)));
    client = OpenFeatureAPI.getInstance().getClient();

    if (body == null) {
      body = StagingFetch.body();
    }
    JsonNode flags = Inputs.flags(body);
    Inputs.Workflow wf = null;
    for (Inputs.Workflow w : Inputs.workflows(profile)) {
      if (w.id.equals(workflow)) {
        wf = w;
      }
    }
    if (wf == null) {
      throw new IllegalStateException("No workflow " + workflow + " in workflows.yaml");
    }
    List<Evaluations.Check> checks = Evaluations.check(client, flags, List.of(wf));
    Evaluations.Check c = checks.get(0);
    if (!c.pass) {
      throw new IllegalStateException(
          "CORRECTNESS MISMATCH " + profile + "/" + workflow + ": expected "
              + c.expectedVariant + ", " + c.detail);
    }
    call = Evaluations.call(wf.flagKey, flags.get(wf.flagKey).path("variationType").asText());
    ctx = Inputs.evaluationContext(wf.matchingContext);
  }

  @TearDown(Level.Trial)
  public void tearDown() {
    OpenFeatureAPI.getInstance().shutdown();
    if (server != null) {
      server.close();
    }
  }

  @Benchmark
  public Object evaluate() {
    return call.evaluate(client, ctx);
  }
}
