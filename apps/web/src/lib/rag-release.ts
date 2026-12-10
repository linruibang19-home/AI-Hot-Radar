import evaluation from "../data/eval-summary.json";
import gate from "../data/release-gate.json";

const { retrieval, generation, specialist } = evaluation.release;

export const historicalReleasePassed =
  retrieval["recall@20"] >= gate.recall_at_20_min &&
  generation.citation_coverage >= gate.citation_coverage_min &&
  generation.support_supported >= gate.support_supported_min &&
  generation.presupposition_asserted_rate <= gate.presupposition_asserted_rate_max &&
  generation.over_refusal_rate <= gate.over_refusal_rate_max &&
  Object.keys(generation.over_refusal_causes ?? {}).every((cause) =>
    gate.stochastic_refusal_causes.includes(cause)
  ) &&
  (!gate.specialist_must_pass || specialist.passed);
