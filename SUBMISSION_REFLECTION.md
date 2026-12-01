# Submission summary and reflection

## Original plan and priorities

I wanted to deliver as much useful functionality as I could in the time available:
a read-only repository review agent, a structured report with traceable evidence,
and enough automated testing to diagnose failures and develop confidently. I explored
local Ollama and a free hosted API in parallel so I could choose the more efficient
route for completing the assignment. OpenRouter proved faster and more stable in my
testing, so I chose it for the submission sample.

## Completed work

- A tool-calling review loop with read-only workspace access, validated tool arguments,
  incremental report records, and Markdown rendered from structured JSON.
- Evidence checks and a trajectory linking report citations to the source the agent
  received, together with retry handling, budget accounting, and partial output.
- JSONL checkpoints and linked resume attempts, with automated recovery and replay checks.
- Automated tests across four repository fixtures and a saved real OpenRouter sample
  that completed in four LLM calls. The latest recorded offline suite passed with
  255 tests and one skipped live-only test.

The working report, evidence tracing, and recoverable runs are the results I value
most. Automated tests make failures easier to diagnose and changes easier to verify.

## Remaining work and limitations

My next priority is to harden cost and retry edge cases, especially distinguishing
temporary failures from exhausted quota and avoiding retries that cannot help.
A zero-dollar model still has a limited request allowance. I would validate a real
interrupted OpenRouter run followed by resume, beyond the existing offline recovery tests.

I would also review more generated reports and JSON artifacts against the assignment:
check attack-surface coverage, agreement between representations, and whether each
explanation actually follows from its evidence. Citation matching alone does not prove
a security claim, and a completed run does not establish report quality. Provider
rotation remains unfinished; Gemini live validation is incomplete.

## Personal reflection

I had a useful proof of concept quickly, but underestimated how much time planning
and integration testing would take. Working with an AI assistant still required me
to clarify requirements, review decisions, and check the results. Much of the later
effort went into getting successful end-to-end runs reliable.

The biggest surprise was how quickly retries across models consumed the free API
request allowance and limited further testing. Retries were intended to improve
resilience, but without understanding the provider's actual limits, they could use
up the capacity I needed to diagnose the problem. The saved sample completed in four
LLM calls; failed attempts and retries made the wider development process less efficient.
Dollar budgets and request quotas need separate attention, even when API spending is zero.

If I started again, I would begin with OpenRouter and one repository, learn its limits,
and establish a repeatable successful review before expanding to other providers and
repository types. I built four integration fixtures, but would change the order of
that work. I would then test interruption and resume, harden retry and accounting
edge cases, and inspect the reports themselves against the requirements. My takeaway
is that producing a report is an early milestone; making runs efficient, diagnosable,
recoverable, and trustworthy takes deliberate validation.

## Time, model, and cost

I spent approximately **16 hours of focused work**: about 2 hours on Saturday night
understanding requirements and planning, 10 hours on Monday implementing and
integration-testing, and 4 hours on Tuesday diagnosing issues and aligning the final
deliverables. This is a retrospective estimate, not a tracked total, and excludes
unattended test/model waiting time. OpenRouter used
free-tier models, with $0 actual OpenRouter API spending. The submission sample used
the OpenRouter fallback chain configured with `baidu/ernie-5.5-flash-preview:free`;
the actual served models are recorded in its trajectory. Local experiments used Ollama
with `qwen3:4b-instruct-secrev`.

Ziv's email allowed additional time beyond the eight-hour guideline and a repository
of my choice. The sample reviews the project's deliberately vulnerable Flask fixture.
