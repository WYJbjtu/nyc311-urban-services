"""Shared input, evidence and answer contracts. No model-authored links or statistics."""

from datetime import date, timedelta
from typing import Annotated, Literal, Self

from pydantic import Field, StrictInt, model_validator

from backend.app.db.reader import SOURCE
from backend.app.schemas.atlas import Group, Stats
from backend.app.schemas.geography import BOROUGHS, DISTRICTS
from backend.app.schemas.query import Cohort, Label, Parameters

ToolName = Literal[
    "resolve_area",
    "resolve_problem",
    "get_data_coverage",
    "get_area_summary",
    "get_grouped_statistics",
    "get_request_trend",
    "get_closure_statistics",
]
Status = Literal[
    "success",
    "empty",
    "partial",
    "unavailable",
    "unverified",
    "invalid_parameters",
    "ambiguous_area",
    "ambiguous_problem",
    "unsupported",
    "suppressed",
    "clarify",
    "database_timeout",
    "database_unavailable",
    "provider_failure",
    "budget_exhausted",
    "cancelled",
]
USABLE = {"success", "empty", "partial"}
Dimension = Literal["problems", "agencies", "boroughs", "districts"]
Grain = Literal["daily", "weekly", "monthly"]
Day = Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]


class Dates(Parameters):
    start: Day
    end_inclusive: Day

    def cohort(self) -> Cohort:
        last = date.fromisoformat(self.end_inclusive)
        if last == date.max:
            raise ValueError("No following midnight")
        return Cohort(
            start=self.start,
            end=(last + timedelta(days=1)).isoformat(),
            **self.model_dump(include={"borough", "district", "category_label"}),
        )

    @model_validator(mode="after")
    def validate_cohort(self) -> Self:
        self.cohort()  # shared edition date limits and exact district/borough checks
        return self


class Scope(Dates):
    borough: Literal[*BOROUGHS] | None = None
    district: StrictInt | None = Field(
        None, description="Reported three-digit code; requires borough"
    )
    category_label: Label | None = Field(None, description="Exact verified label, or null for all")


class Ranking(Scope):
    dimension: Dimension
    limit: StrictInt = Field(default=5, ge=1, le=20)

    @model_validator(mode="after")
    def valid_level(self) -> Self:
        if self.dimension == "boroughs" and self.borough:
            raise ValueError("Borough ranking requires city scope")
        if self.dimension == "districts" and (not self.borough or self.district):
            raise ValueError("District ranking requires one borough")
        return self


class Trend(Scope):
    granularity: Grain

    @model_validator(mode="after")
    def bounded_days(self) -> Self:
        q = self.cohort()
        if self.granularity == "daily" and (q.end - q.start).days > 92:
            raise ValueError("Use weekly or monthly beyond 92 days")
        return self


class Term(Parameters):
    name: Annotated[Label, Field(max_length=100)]


class Area(Parameters):
    name: str
    level: Literal["city", "borough", "reported district"]
    identifier: str
    parent: str | None = None


class Place(Parameters):
    borough: Literal[*BOROUGHS] | None = None
    district: StrictInt | None = None

    @model_validator(mode="after")
    def canonical(self) -> Self:
        if self.district is not None and (
            self.district not in DISTRICTS or DISTRICTS[self.district][0] != self.borough
        ):
            raise ValueError("Not a regular board of this borough")
        return self

    @property
    def level(self) -> str:
        return "district" if self.district else "borough" if self.borough else "city"


Metric = Literal["summary", "ranking", "trend", "closure", "coverage"]


class Analysis(Parameters):
    """Portable analytical intent; unresolved slots are not executable filters."""

    dataset: Literal[SOURCE] = SOURCE
    places: tuple[Place, ...] = Field(default=(), max_length=2)
    dates: Dates | None = None
    category_label: Label | None = None
    metric: Metric | None = None
    dimension: Dimension | None = None
    granularity: Grain | None = None
    limit: StrictInt | None = Field(None, ge=1, le=20)


class ValidatedIntent(Analysis):
    """User-derived filters validated against the closed analytical tool contracts."""

    places: tuple[Place, ...] = Field(min_length=1, max_length=2)
    dates: Dates
    metric: Metric
    source: Literal["explicit", "history", "attempted", "clarification"]
    date_source: Literal["explicit", "inherited", "relative"]
    label_verified: bool


class Attempted(Parameters):
    """A signed reference, never an executed result or a provider instruction."""

    intent: ValidatedIntent
    turn_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    conversation_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    status: Literal["provider_failure", "database_timeout", "database_unavailable", "unverified"]
    stage: str = Field(pattern=r"^[a-z_]{1,40}$")
    proof: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")


class Pending(Parameters):
    needs: Literal["dates", "area", "problem", "limit", "metric"]
    draft: Analysis
    board: StrictInt | None = Field(None, ge=1, le=18)
    options: list[Label] = Field(default_factory=list, max_length=20)
    discovery: str | None = Field(None, max_length=100)
    proof: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")


class Context(Parameters):
    scope: Scope
    comparison: str | None = Field(None, pattern=r"^[0-9a-f]{32}$")
    proof: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")
    tool_name: ToolName
    limit: StrictInt | None = Field(None, ge=1, le=20)
    dimension: Dimension | None = None
    granularity: Grain | None = None


class Question(Parameters):
    message: Annotated[Label, Field(max_length=750)]
    history: list[Context] = Field(default_factory=list, max_length=2)
    pending: Pending | None = None
    attempted: Attempted | None = None


class Coverage(Parameters):
    status: Literal["complete", "partial", "unavailable"]
    complete_months: list[str]
    partial_months: list[str]


class Provenance(Parameters):
    dataset: str = SOURCE
    edition: str | None = None


class Result(Parameters):
    stats: Stats | None = None
    items: list[Group] = Field(default_factory=list, max_length=92)
    limit: StrictInt | None = Field(None, ge=1, le=20)
    dimension: Dimension | None = None
    granularity: Grain | None = None
    truncated: bool = False
    areas: list[Area] = Field(default_factory=list, max_length=5)
    labels: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def consistent(self) -> Self:
        s = self.stats
        if s and (
            min(
                s.count,
                s.closed,
                s.eligible,
                s.missing_close,
                s.negative,
                s.other_status,
                s.over_year,
            )
            < 0
            or s.closed + s.other_status != s.count
            or s.eligible + s.missing_close + s.negative != s.closed
            or s.over_year > s.eligible
            or (s.hours is None) != (not s.eligible)
            or (s.hours is not None and not 0 <= s.hours < float("inf"))
            or (s.closed_percent is None) != (not s.count)
            or (s.count and not abs(s.closed_percent - 100 * s.closed / s.count) < 1e-8)
        ):
            raise ValueError("Inconsistent closure partition")
        if self.limit and len(self.items) > self.limit:
            raise ValueError("Ranking exceeded requested size")
        if any(row.count <= 0 for row in self.items):
            raise ValueError("Expected observed groups")
        return self


class Evidence(Parameters):
    query_id: str
    # Internal binding only. Raw provider identifiers never enter receipts or UI data.
    call_id: str | None = Field(None, exclude=True, repr=False)
    batch: int = Field(1, ge=1)
    tool_name: ToolName | Literal["unknown"]
    status: Status
    scope: Scope | None = None
    coverage: Coverage | None = None
    provenance: Provenance = Provenance()
    data: Result | None = None
    warnings: list[str] = []
    db_ms: float | None = None
    verification_ms: float | None = None


class Attempt(Parameters):
    """One admitted HTTP request, including failed attempts. Never store wire messages."""

    request_id: str
    round_number: int
    started_at: str
    offset_ms: float
    ended_ms: float | None = None
    estimated_input: int
    reserved_usd: float = 0
    hypothetical_usd: float | None = None
    pricing_version: str
    reasoning: Literal["disabled", "low", "high", "max"] | None = None
    stage: str | None = None
    retry_after: float | None = None
    tier: str | None = None
    reasoning_tokens: int | None = None
    http_status: int | None = None
    retry: bool
    http_ms: float = 0
    returned_model: str | None = None
    finish_reason: str | None = None
    failure: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_hit_tokens: int | None = None
    cache_miss_tokens: int | None = None
    estimated_usd: float | None = None


class DBOperation(Parameters):
    operation_id: str
    batch: int
    offset_ms: float
    duration_ms: float | None = None
    checkout_ms: float | None = None
    transaction_ms: float | None = None
    queries: list[dict] = Field(default_factory=list)
    status: str = "started"


class Recovery(Parameters):
    category: str
    stage: str
    strategy: Literal[
        "transport_retry",
        "protocol_retry",
        "proposal_repair",
        "schema_repair",
        "renderer",
        "local_clarification",
    ]
    offset_ms: float
    round_number: int
    duration_ms: float = 0
    wait_ms: float = 0
    reused_evidence: list[str] = Field(default_factory=list)
    resolved: bool = False


class Execution(Parameters):
    run_id: str
    schema_version: int = 3
    stage: str = "initial"
    original_failure: str | None = None
    failure_stage: str | None = None
    recovery: list[Recovery] = Field(default_factory=list)
    recovery_ms: float = 0
    additional_http: int = 0
    additional_tools: int = 0
    additional_input: int | None = 0
    additional_output: int | None = 0
    additional_usd: float | None = 0
    reused_tools: int = 0
    repeated_tools: int = 0
    fallback: bool = False
    outcome: Literal[
        "normal_success",
        "recovered_success",
        "degraded_success",
        "partial",
        "clarification_required",
        "unsupported",
        "unavailable",
        "failed",
        "cancelled",
    ] = "failed"
    intent_source: str | None = None
    validated: bool = False
    attempted_retained: bool = False
    attempted_parent: bool = False
    published_ids: list[str] = Field(default_factory=list)
    session_id: str | None = None
    conversation_id: str | None = None
    turn_id: str | None = None
    campaign_id: str | None = None
    policy: str = "observe"
    limits: dict = Field(default_factory=dict)
    crossings: list[dict] = Field(default_factory=list)
    started_at: str | None = None
    completed_at: str | None = None
    termination: str | None = None
    grounded: bool | None = None
    rounds: list[dict] = Field(default_factory=list)
    timeline: list[dict] = Field(default_factory=list)
    operations: list[DBOperation] = Field(default_factory=list)
    reasoning_tokens: int | None = None
    successful_responses: int = 0
    failed_requests: int = 0
    repeated_calls: int = 0
    recovery_attempts: int = 0
    provider: str = "unknown"
    returned_model: str | None = None
    failure: str | None = None
    attempts: list[Attempt] = Field(default_factory=list)
    retries: int = 0
    http_ms: float = 0
    verification_ms: float = 0
    validation_ms: float = 0
    date_source: str | None = None
    resumed: bool = False
    filled_fields: list[str] = Field(default_factory=list)
    blocked_slot: str | None = None
    overhead_ms: float = 0
    cache_hit_tokens: int | None = None
    cache_miss_tokens: int | None = None
    estimated_usd: float | None = None
    explanation_source: Literal["validated_model", "renderer"] | None = None
    model: str
    model_calls: int = 0
    tool_calls: int = 0
    model_ms: float = 0
    db_ms: float = 0
    elapsed_ms: float = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    exhausted: Literal["time", "tools", "rounds", "size", "input", "campaign", "ui"] | None = None


class Action(Parameters):
    query_id: str
    page: Literal["explore", "quick-analysis"]


class Answer(Parameters):
    status: Status
    answer: str = Field(max_length=4096)
    interpretation: str | None = None
    references: list[str]
    evidence: list[Evidence]
    actions: list[Action]
    history: list[Context] = Field(max_length=2)
    pending: Pending | None = None
    attempted: Attempted | None = None
    execution: Execution
