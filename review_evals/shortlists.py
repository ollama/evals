"""Curated starting comparisons. Model connection settings live in catalog.py."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Candidate:
    model: str
    rationale: str
    source: str


@dataclass(frozen=True)
class Shortlist:
    workload: str
    task: str
    reviewed_on: str
    candidates: tuple[Candidate, ...]
    limitation: str


CODEPANEL = "https://codepanel.ai/benchmarks/methodology"
IRONBEE = "https://ironbee.ai/blog/the-honest-raw-llm-code-review-benchmark"
OFFICE_QA = "https://huggingface.co/moonshotai/Kimi-K3.1-Pro"
GLM = "https://huggingface.co/zai-org/GLM-5.3"
GLM_FLASH = "https://huggingface.co/zai-org/GLM-5.3-Flash"

SHORTLISTS = {
    "pr": Shortlist(
        "review", "PR review", "2026-12-16",
        (Candidate("deepseek-v4.1-flash", "DeepSeek placed on IronBee's cost–quality frontier for PR review.", IRONBEE),
         Candidate("glm-5.3-flash", "CodePanel reports 61% of known bugs caught, with every review completed, in its own harness.", CODEPANEL)),
        "Review harnesses differ. Check missed bugs and unsupported findings on the selected changes.",
    ),
    "security": Shortlist(
        "review", "Security review of code changes", "2026-12-09",
        (Candidate("glm-5.3", "Z.ai reports a CyberGym result for this model, an adjacent security capability signal.", GLM),
         Candidate("deepseek-v4.1-flash", "IronBee's general code-review results provide a cost-focused comparison. Security-specific recall is unknown.", IRONBEE)),
        "Neither source measures security findings and false alarms on the customer's diffs.",
    ),
    "document-qa": Shortlist(
        "bot", "Answering questions from documents", "2026-12-09",
        (Candidate("kimi-k3.1-pro", "Moonshot reports 64.4 on OfficeQA Pro v2, which asks questions about a document collection.", OFFICE_QA),
         Candidate("deepseek-v4.1-flash", "Moonshot reports 40.4 for the October 17 Flash snapshot on the same document tasks.", OFFICE_QA)),
        "The benchmark used PDF page images in Claude Code at maximum reasoning. Test retrieval, citation support and handling of missing answers in the app.",
    ),
    "tool-use": Shortlist(
        "bot", "Looking up or changing app data with tools", "2026-12-09",
        (Candidate("glm-5.3-flash", "Z.ai reports 48.8 on AutomationBench v1.0.6 for Flash.", GLM_FLASH),
         Candidate("glm-5.3", "Z.ai reports 48.2 on the same automation benchmark and 73.0 on Toolathlon Verified.", GLM)),
        "These benchmarks use their own tools. Verify tool arguments, saved changes and the accuracy of confirmations in this app.",
    ),
}
