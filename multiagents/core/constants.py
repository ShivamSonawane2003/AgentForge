# ── Worker execution ──────────────────────────────────────────────────────────
WORKER_TIMEOUT_SECS    = 600
WORKER_MAX_ITERATIONS  = 15
WAVE_TIMEOUT_SECS      = 600
ALL_WORKERS_TIMEOUT_SECS = 600
WORKER_MAX_RETRIES     = 3

# ── Decision agent — route values ─────────────────────────────────────────────
ROUTE_DIRECT        = "direct"
ROUTE_ANALYSIS_ONLY = "analysis_only"
ROUTE_FULL_PIPELINE = "full_pipeline"
ROUTE_CLARIFY       = "clarify"
VALID_ROUTES        = {ROUTE_DIRECT, ROUTE_ANALYSIS_ONLY, ROUTE_FULL_PIPELINE, ROUTE_CLARIFY}

# ── Decision agent — complexity levels ───────────────────────────────────────
COMPLEXITY_LOW       = "low"
COMPLEXITY_MEDIUM    = "medium"
COMPLEXITY_HIGH      = "high"
COMPLEXITY_VERY_HIGH = "very_high"
VALID_COMPLEXITY     = {COMPLEXITY_LOW, COMPLEXITY_MEDIUM, COMPLEXITY_HIGH, COMPLEXITY_VERY_HIGH}

# ── Decision agent — risk levels ──────────────────────────────────────────────
RISK_LOW      = "low"
RISK_MEDIUM   = "medium"
RISK_HIGH     = "high"
RISK_CRITICAL = "critical"
VALID_RISK    = {RISK_LOW, RISK_MEDIUM, RISK_HIGH, RISK_CRITICAL}

# ── Decision agent — diagnostic preview limits ───────────────────────────────
DETAIL_PREVIEW_CHARS = 2500
DETAIL_MAX_CHARS     = 25000

# ── Analyst node timeout ──────────────────────────────────────────────────────
ANALYST_TIMEOUT_SECS = 630

