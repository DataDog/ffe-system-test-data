package bench;

import java.util.ArrayList;
import java.util.List;

/** Prints the workflow ids of workflows.yaml, comma-separated, for the JMH -p option. */
public final class ListWorkflows {
  public static void main(String[] args) throws Exception {
    List<String> ids = new ArrayList<>();
    for (Inputs.Workflow w : Inputs.workflows(args.length > 0 ? args[0] : "small")) {
      ids.add(w.id);
    }
    System.out.println(String.join(",", ids));
  }
}
