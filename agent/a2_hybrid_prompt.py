"""A2 strategy with an optional hypothesis-elimination step from 4f19fb0."""

from agent.a2_prompt import compact, system_prompt
from baselines.b1_single_shot import FAULT_DESCRIPTIONS

METHOD = """Form 2-3 plausible hypotheses. Start with the cheapest checks that distinguish
them. Refine the hypotheses after each observation. Rule out plausible alternatives with
observed evidence before concluding. Do not cite a hypothesis as evidence.
"""


def hybrid_prompt(native: bool, hypotheses: bool) -> str:
    text = system_prompt()
    strategy = METHOD if hypotheses else ""
    if not native:
        return strategy + text
    # Keep the frozen A2 investigation and submission instructions in sync. Fail closed
    # if the original prompt's sections change. Tool schemas travel via the API.
    start = text.index("Request 1 to")
    end = text.index("Final format")
    candidate = text.index('Include "interface"', end)
    sample = text.index('{"status":', candidate)
    rules = text.index("Use status diagnosed", sample)
    contract = text.index('{"fault_types":', rules)
    return (
        text[: text.index("Return one JSON")]
        + "Use only function calls. Call submit_diagnosis alone to finish.\n"
        + strategy
        + text[start:end]
        + text[candidate:sample]
        + text[rules:contract]
        + compact({"fault_types": FAULT_DESCRIPTIONS})
    )
