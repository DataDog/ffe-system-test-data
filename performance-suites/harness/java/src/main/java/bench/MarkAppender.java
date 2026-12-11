package bench;

import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.AppenderBase;

/**
 * Records the time of SDK lifecycle log lines. The SDK exposes no public download or parse
 * callback; its debug line "agentless configuration applied" is written after the HTTP response
 * is read, decoded and parsed, and the configuration is handed to the evaluator.
 */
public final class MarkAppender extends AppenderBase<ILoggingEvent> {
  static volatile long configAppliedNanos;

  @Override
  protected void append(ILoggingEvent event) {
    String m = event.getMessage();
    if (m == null) {
      return;
    }
    long now = System.nanoTime();
    if (configAppliedNanos == 0 && m.startsWith("Feature Flags agentless configuration applied")) {
      configAppliedNanos = now;
    }
  }
}
