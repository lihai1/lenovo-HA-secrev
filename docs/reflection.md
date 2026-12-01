# Reflection

What surprised me most was how much time working with AI required before implementation
and during validation. Developing the initial specification with an AI assistant took
longer than I expected: I still had to clarify requirements, compare options and review
the decisions. Producing a detailed plan was only part of the work.

I also underestimated the time needed to test local Ollama and OpenRouter in parallel
sessions. They presented different challenges. The local path involved GPU setup, model
loading, prompt-cache stalls and structured-output behavior. OpenRouter avoided that local
runtime work, but introduced rate limits, quota exhaustion and malformed tool-call
arguments. Running both paths in parallel did not remove the need to diagnose failures
and check the resulting reports.

I chose OpenRouter as the main submission path because it was faster to test and more
stable in my environment. That was a practical choice based on these runs, not a claim
that hosted models are always more reliable. The local path remained useful for exploring
self-hosting, but it expanded the work beyond the assignment's core requirements.

What I would change is the order and scope of validation: time-box the initial specification,
choose one provider, and get a small real-model review working before exploring alternatives.
Use deterministic tests for the harness contracts and live runs for model behavior and
report quality. The work exceeded the eight-hour cap; next time I would defer the second
provider path and stop with a thinner, honestly documented result.
