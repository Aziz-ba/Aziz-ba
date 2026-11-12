"""
Daily contribution script.
Picks repos, reads real files, asks a free LLM for one meaningful improvement
(search/replace edits), validates, then commits and pushes.

Providers tried in order:
  1. Groq  (GROQ_API_KEY) — open-source models, very reliable free tier
  2. Gemini / any OpenAI-compatible endpoint (LLM_API_KEY + optional LLM_URL/MODELS)

COMMITS_PER_RUN different repos are committed per run.
The workflow fires every 2 hours; MAX_COMMITS_PER_DAY caps the daily total.
"""

import datetime
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

OWNER = "Aziz-ba"
COMMITS_PER_RUN   = 2   # repos committed per run
MAX_COMMITS_PER_DAY = 20  # safety cap across all runs

_GROQ_URL    = "https://api.groq.com/openai/v1/chat/completions"
_GROQ_MODELS = [
    "llama-3.3-70b-versatile",
    "llama-3.1-70b-versatile",
    "mixtral-8x7b-32768",
    "llama3-70b-8192",
]

REPOS = [
    # Core showcase repos
    ("rest-api-nodejs",          "JavaScript/Node.js",  "Express REST API with JWT auth, SQLite, pagination, Jest tests, Swagger docs, Docker"),
    ("imdb-rating-nlp",          "Python",              "NLP ML study: TF-IDF baseline and DistilBERT models to predict IMDb ratings, predict CLI"),
    ("fabric-movie-analytics",   "Python",              "Pandas medallion pipeline Bronze/Silver/Gold + real insights + Streamlit dashboard"),
    ("web-scraper-js",           "JavaScript/Node.js",  "Web scraper with retries, exponential backoff, CLI, Jest tests, two real examples"),
    ("iot-sensor-telemetry",     "Python/Docker",       "IoT full stack: MQTT Mosquitto + InfluxDB + Grafana + sensor simulator, no hardware needed"),
    ("socioeconomic-ml",         "Python",              "RandomForest on 100k French socioeconomic data, R2=0.683, feature importance chart"),
    ("london-boroughs-dataviz",  "Python",              "Wikipedia scraper + matplotlib charts + Streamlit/Plotly OSM map of London boroughs"),
    ("lol-champion-analysis",    "Python",              "EDA on League of Legends champion stats, win/pick rates by role, team composition"),
    ("infrastructure-as-code",   "Terraform/HCL",       "AWS EC2 with Terraform for_each, GitHub Actions CI, Makefile, hardened security groups"),
    ("cicd-jenkins-docker",      "Groovy/Docker",       "Jenkins declarative pipeline + Docker + Kubernetes rolling deploy for a Node app"),
    # Data & analysis
    ("data-lake-project",        "Python/SQL",          "Data lake with DuckDB local repro, Snowflake SQL, Streamlit dashboard, CSV export"),
    ("covid-mortality-analysis", "Python",              "Analysis of COVID mortality vs smoking and age factors, matplotlib charts"),
    ("movie-review-sentiment",   "Python",              "Sentiment analysis on movie reviews using transformers pipeline"),
    ("r-data-analysis",          "R",                   "Statistical analysis report: regression, logistic classification, Ligue1 EDA in R Markdown"),
    # Web & portfolio
    ("cv",                       "HTML/CSS/JS",         "Creative animated portfolio/CV site: data-network canvas, typed role, scroll reveals, timeline"),
    ("portfolio-website",        "HTML/CSS/JS",         "GitHub Pages responsive portfolio with project cards and skill badges"),
    # DevOps & security
    ("cybersecurity-labs",       "Python",              "Cryptography (Caesar, Vigenere, RSA, AES) and network analysis labs"),
    # JavaScript apps
    ("CRUDTD",                   "JavaScript/React",    "React CRUD todo app with localStorage default or json-server REST via env flag"),
    # Profile
    ("Aziz-ba",                  "Markdown",            "GitHub profile README: skills stack, categorized projects, stats widgets"),
    # C#
    ("csharp-console-app",       "C#",                  "C# .NET 8 console menu app with CRUD operations, 195-line real project"),
]

# Generic fallback — used when a repo has no specific roadmap entry
IMPROVEMENT_TYPES = [
    "Add a meaningful new feature or extend existing functionality with real logic",
    "Add comprehensive tests covering important edge cases and error scenarios",
    "Improve error handling, input validation, and defensive programming",
    "Add or significantly improve documentation: detailed README section, usage examples, or architecture notes",
    "Refactor for clarity: better variable naming, reduced complexity, improved code structure",
    "Improve DevOps setup: add or enhance CI workflow steps, Makefile targets, or Dockerfile layers",
    "Add a new chart, analysis insight, or data visualization with real data from the project",
    "Fix a real bug, remove dead code, or resolve a code smell found in the existing files",
    "Add type hints, JSDoc annotations, or inline documentation for key functions",
    "Improve the README with a concrete usage example, a comparison table, or a Key Findings section",
]

# Per-repo vision: the real-world project each study repo should grow into.
# Included verbatim in the LLM prompt so Gemini knows the bigger picture.
VISIONS = {
    "rest-api-nodejs":
        "a production-ready REST API starter kit: rate limiting, structured logging, health endpoint, "
        "RFC 7807 error format, OpenAPI spec, security headers, and full integration-test suite",
    "imdb-rating-nlp":
        "an end-to-end reproducible ML benchmark: cross-validated model comparison table (MAE/RMSE/R²), "
        "SHAP feature importance, learning curves, and a FastAPI /predict inference endpoint",
    "fabric-movie-analytics":
        "a locally reproducible medallion pipeline: data quality checks at each layer, "
        "genre-trend analysis, a Streamlit dashboard with drill-down filters, and a Makefile pipeline",
    "web-scraper-js":
        "a reusable scraper library: two real-world target examples, configurable throttling, "
        "CSV export, JSDoc API reference, robots.txt compliance check, and proxy support",
    "iot-sensor-telemetry":
        "a production IoT stack running fully in Docker: pre-configured Grafana dashboard JSON, "
        "realistic anomaly/drift patterns in the simulator, threshold alerting, and an architecture diagram",
    "socioeconomic-ml":
        "a rigorous ML experiment: 5-fold cross-validation, model comparison table, SHAP explainability, "
        "sklearn Pipeline with preprocessing, joblib persistence, and a model card in the README",
    "london-boroughs-dataviz":
        "an interactive data story: Plotly choropleth map, additional data dimensions (crime/housing), "
        "a data refresh pipeline, and a Key Findings narrative section",
    "lol-champion-analysis":
        "an interactive analysis platform: radar charts per champion, tier-list generator, "
        "win/pick/ban composite scoring, champion synergy matrix, and a Key Findings section",
    "infrastructure-as-code":
        "a real IaC reference architecture: dynamic AMI lookup, variable validation, security scanning "
        "(tfsec/checkov), cost estimate in README, multi-env tfvars, and a destroy workflow",
    "cicd-jenkins-docker":
        "a realistic CI/CD reference: post-deploy smoke test, rollback on failure, "
        "stage timeouts, Kubernetes resource limits, and a full pipeline-flow diagram in the README",
    "data-lake-project":
        "a locally reproducible data lake demo: DuckDB local mode substituting for Snowflake, "
        "data quality assertions, Makefile stages, star schema diagram, and a time-series Streamlit chart",
    "covid-mortality-analysis":
        "a rigorous statistical analysis: Pearson/Spearman tests with p-values and CIs, "
        "per-continent breakdowns, interactive Plotly choropleth, multivariate regression, and outlier analysis",
    "movie-review-sentiment":
        "an end-to-end NLP pipeline: FastAPI /analyze endpoint, batch CSV export, "
        "sentiment-over-time chart, summary statistics (% positive/negative), and a Dockerfile",
    "r-data-analysis":
        "a reproducible statistical report: rendered HTML from R Markdown, additional tests "
        "(ANOVA, chi-squared), data dictionary, and step-by-step reproducibility instructions",
    "cv":
        "a fully polished personal brand site: dark/light toggle with localStorage, "
        "Open Graph meta tags, print CSS for PDF export, keyboard accessibility, and copy-email button",
    "portfolio-website":
        "a professional portfolio: tag-based project filtering, Open Graph meta tags, "
        "live-demo + source dual links per card, and a sitemap.xml",
    "cybersecurity-labs":
        "a hands-on security learning platform: chi-squared English detection for cipher cracking, "
        "password entropy calculator, LSB steganography lab, and structured lab guide with learning objectives",
    "CRUDTD":
        "a full-featured CRUD app: client-side search/filter, column sorting, form validation "
        "with error messages, loading skeleton, delete confirmation dialog, and error boundary component",
    "Aziz-ba":
        "an impressive GitHub profile: 'What I'm building' section, skills organized by category, "
        "current streak widget, and a 'Learning in public' log entry",
    "csharp-console-app":
        "a well-structured .NET showcase: xUnit tests, input validation, help command, "
        "structured exception handling, and a Spectre.Console-style welcome banner",
}

# Per-repo concrete task lists — specific steps toward the VISION above.
# Each task is actionable in a single file and meaningful on its own.
ROADMAP = {
    "rest-api-nodejs": [
        "Add express-rate-limit middleware to app.js with per-route window and max configuration",
        "Add morgan HTTP request logging with a custom token for a unique X-Request-Id header",
        "Add a /health GET endpoint that checks database connectivity and returns {status, db, uptime}",
        "Add Helmet.js security headers middleware and document the headers it sets in the README",
        "Add express-validator input validation to the POST /users and POST /posts routes",
        "Add an error-handler middleware that maps known error types to RFC 7807 Problem Details JSON",
        "Add a comprehensive README section with curl examples for every endpoint including auth",
        "Add Jest integration tests for the full user lifecycle: register → login → CRUD → delete",
    ],
    "imdb-rating-nlp": [
        "Add 5-fold cross-validation to the TF-IDF/Ridge pipeline and print mean ± std MAE and R²",
        "Add a model comparison table to README: TF-IDF/Ridge vs USE vs DistilBERT with MAE, RMSE, R²",
        "Add SHAP summary plot for the TF-IDF/Ridge model showing top-20 predictive n-grams",
        "Add learning curves (train vs validation MAE per epoch) for the DistilBERT fine-tuning",
        "Add a FastAPI /predict endpoint that loads the saved TF-IDF model and returns a predicted rating",
        "Add error analysis: print the 10 worst predictions with actual rating, predicted rating, and review snippet",
        "Add pinned requirements.txt with exact versions and a 'Reproduce' section in the README",
    ],
    "fabric-movie-analytics": [
        "Add data quality checks between Bronze and Silver: null %, duplicate rows, schema drift alerts printed to console",
        "Add a genre-decade pivot table: average rating and count by genre for each decade in the Gold layer",
        "Add an end-to-end test script using a 50-row sample CSV that runs the full pipeline with no cloud dependencies",
        "Add a Key Findings section to README with 5 concrete insights derived from the data",
        "Add a Makefile with targets: bronze, silver, gold, dashboard, test, clean",
        "Add a Streamlit bar chart showing top-10 genres by average rating with error bars",
    ],
    "web-scraper-js": [
        "Add a second real example scraper targeting Books to Scrape (books.toscrape.com) that extracts title, price, rating",
        "Add configurable throttling: MIN_DELAY_MS and MAX_DELAY_MS env vars with jittered sleep between requests",
        "Add a CSV export helper using fast-csv or a manual implementation that takes an array of objects and a filename",
        "Add a robots.txt fetcher that warns (but does not block) when the target path is disallowed",
        "Add JSDoc @param/@returns annotations to all public Scraper class methods",
        "Add a --format flag to the CLI: --format json (default) or --format csv",
    ],
    "iot-sensor-telemetry": [
        "Add a Grafana provisioning JSON file (dashboards/telemetry.json) with temperature and humidity panels pre-configured",
        "Add realistic sensor drift to the simulator: temperature drifts ±0.3°C per 10 readings with occasional spikes",
        "Add an InfluxDB task (Flux script) in a tasks/ folder that alerts when temperature exceeds 35°C for 3+ readings",
        "Add an ASCII architecture diagram to the README showing ESP32 → MQTT → InfluxDB → Grafana flow",
        "Add healthcheck entries to docker-compose.yml for the MQTT broker and InfluxDB services",
        "Add a docker-compose.override.yml with the sensor simulator service for local development",
    ],
    "socioeconomic-ml": [
        "Add 5-fold StratifiedKFold cross-validation to the RandomForest model and print mean ± std for R², MAE, RMSE",
        "Add a linear regression baseline model and print a comparison table: LinearRegression vs RandomForest",
        "Add SHAP summary plot (bar chart of mean |SHAP| values) for the top-15 features using matplotlib fallback if shap is unavailable",
        "Add sklearn Pipeline with ColumnTransformer: StandardScaler for numerical, OneHotEncoder for categorical features",
        "Add joblib model persistence: save the trained pipeline to models/rf_pipeline.joblib and add load/predict CLI command",
        "Add a data distribution section to the README with a histogram of the target variable and class balance table",
        "Add hyperparameter grid search (GridSearchCV) for n_estimators and max_depth with results printed to console",
    ],
    "london-boroughs-dataviz": [
        "Add an interactive Plotly scatter plot: borough population vs area, sized by density, colored by region",
        "Add a Key Findings section to the README with 5 specific insights from the borough data",
        "Add a borough ranking table sorted by a composite liveability score derived from available metrics",
        "Add a Streamlit sidebar with checkboxes to select which boroughs to highlight on the map",
        "Add a data refresh script that re-scrapes the Wikipedia table and saves to CSV",
        "Add descriptive statistics (mean, median, std) for each numeric column printed at startup",
    ],
    "lol-champion-analysis": [
        "Add a champion tier list function that scores each champion by composite (win_rate × 0.5 + pick_rate × 0.3 + 1/ban_rate × 0.2) and prints S/A/B/C/D tiers",
        "Add radar charts for 6 champion stat dimensions (attack, defense, magic, difficulty, mobility, utility) using matplotlib",
        "Add a Plotly interactive scatter: win rate vs pick rate, colored by role, sized by ban rate — save as HTML",
        "Add a champion synergy section: for each pair of roles, show the highest win-rate two-champion combination",
        "Add a Key Findings section to README with 5 specific statistical insights from the analysis",
        "Add a data freshness header to the README noting which patch the dataset reflects and how to update it",
    ],
    "infrastructure-as-code": [
        "Add a data source block for the latest Amazon Linux 2023 AMI using aws_ami data source with dynamic owner filter",
        "Add variable validation blocks: CIDR range must be valid, instance_type must be in an allowed list",
        "Add a comprehensive outputs.tf file: instance public IPs, DNS names, security group IDs, VPC ID",
        "Add a .tfsec.yml config file with severity thresholds and a tfsec scan step to the GitHub Actions workflow",
        "Add dev.tfvars and prod.tfvars example files with sensible defaults and a 'Multi-environment usage' README section",
        "Add estimated monthly cost comment in README (default t2.micro = ~$8.50/month in eu-west-1)",
        "Add a destroy job to the GitHub Actions workflow triggered manually via workflow_dispatch",
    ],
    "cicd-jenkins-docker": [
        "Add a 'Smoke Test' stage after deployment that runs curl against the /health endpoint and fails the pipeline if it returns non-200",
        "Add a rollback step in a post { failure } block that runs kubectl rollout undo deployment/app",
        "Add timeout(time: 5, unit: 'MINUTES') to each stage in the Jenkinsfile",
        "Add resource limits to the Kubernetes deployment manifest: requests cpu:100m/memory:128Mi, limits cpu:200m/memory:256Mi",
        "Add a full pipeline-flow section to the README with an ASCII diagram showing each stage and its exit conditions",
        "Add a withCredentials block for a SLACK_WEBHOOK env var and a sh step that posts pass/fail notification",
    ],
    "data-lake-project": [
        "Add a local DuckDB mode: when SNOWFLAKE_ACCOUNT env var is not set, run all SQL queries against a local DuckDB file",
        "Add data quality assertion functions: assert_no_nulls(df, cols), assert_no_duplicates(df, key), assert_row_count(df, min_rows)",
        "Add a Makefile with targets: ingest, transform, load, dashboard, test",
        "Add an ASCII star schema diagram to the README showing fact_sales with dimension tables and foreign keys",
        "Add a Streamlit line chart showing row counts by ingestion date to track pipeline health over time",
        "Add a sample data generator script (generate_sample_data.py) that creates 1000 realistic CSV rows for local testing",
    ],
    "covid-mortality-analysis": [
        "Add Pearson and Spearman correlation tests with p-values and 95% confidence intervals for smoking vs mortality",
        "Add a per-continent breakdown: plot smoking vs mortality correlation coefficient for each continent separately",
        "Add an interactive Plotly choropleth world map of COVID mortality rates with hover country details",
        "Add a multivariate OLS regression controlling for both age_median and smoking_rate simultaneously using statsmodels",
        "Add outlier detection: identify the 5 countries that deviate most from the smoking-mortality trend and explain them in the README",
        "Add a methodology section to the README: data sources, date range, exclusion criteria, and known limitations",
    ],
    "movie-review-sentiment": [
        "Add a FastAPI /analyze POST endpoint that accepts {text: str} and returns {sentiment, confidence, label}",
        "Add a batch processing script that reads scraped reviews CSV and appends a sentiment column, saving to reviews_analyzed.csv",
        "Add a sentiment distribution bar chart: show % positive / negative / neutral across all analyzed reviews",
        "Add proper retry and timeout handling to the Selenium scraper with configurable MAX_RETRIES and TIMEOUT_SECONDS",
        "Add a summary statistics function: total reviews, avg sentiment score, most common sentiment, top-10 most positive/negative",
        "Add a Dockerfile for the FastAPI service with multi-stage build: install dependencies then copy app",
    ],
    "r-data-analysis": [
        "Add an ANOVA test comparing Ligue 1 goal-scoring across different team tiers with post-hoc Tukey HSD",
        "Add a chi-squared test for independence between two categorical variables in the dataset",
        "Add a data dictionary table to the README listing each column, its type, range, and meaning",
        "Add reproducibility instructions: R version, renv::restore() command, and sessionInfo() output in README",
        "Add a residual diagnostic plot section to the regression analysis (Q-Q plot, residuals vs fitted)",
        "Add knitr::kable() formatted tables for the main regression summary output in the R Markdown",
    ],
    "cv": [
        "Add a dark/light mode toggle button with localStorage persistence and smooth CSS transition",
        "Add Open Graph meta tags (og:title, og:description, og:image, og:url) for LinkedIn and Twitter sharing",
        "Add a @media print CSS section that hides nav, animations, and canvas for clean PDF output",
        "Add keyboard navigation support: visible :focus-visible outline on all interactive elements",
        "Add a copy-email button that uses the Clipboard API and shows a 'Copied!' tooltip for 2 seconds",
        "Add IntersectionObserver-based active section highlighting in the navigation bar",
    ],
    "portfolio-website": [
        "Add tag-based project filtering: clicking a technology tag shows only matching project cards",
        "Add Open Graph meta tags (og:title, og:description, og:image) and a canonical URL link tag",
        "Add a dual-link component on each project card: 'View source' (GitHub) and 'Live demo' buttons side by side",
        "Add a skeleton loading animation (CSS shimmer) shown while project cards load",
        "Add a sitemap.xml file and a robots.txt with Sitemap reference",
        "Add smooth scroll-to-top button that appears after scrolling past the fold",
    ],
    "cybersecurity-labs": [
        "Add a chi-squared English language detector that scores plaintext candidates and automatically identifies the correct Caesar shift",
        "Add a password entropy calculator that rates strength (bits of entropy) and time-to-crack estimate at 1B guesses/sec",
        "Add a frequency analysis visualizer that plots letter frequency of ciphertext vs expected English frequency using matplotlib",
        "Add a Vigenere cipher key-length detector using the Kasiski test and Index of Coincidence",
        "Add an LSB steganography lab: hide_message(image_path, message) and extract_message(image_path) using PIL/Pillow",
        "Add a structured lab guide in README: learning objectives, expected output, and hints for each lab exercise",
    ],
    "CRUDTD": [
        "Add client-side search: a text input that filters the student table in real time by name or email",
        "Add column sorting: clicking a column header cycles through ascending → descending → unsorted states",
        "Add form validation with error messages: required fields highlighted in red, email format check, min-length for name",
        "Add a loading skeleton component shown while the initial data fetch is in progress",
        "Add a confirmation dialog (using window.confirm or a custom modal) before deleting a student record",
        "Add an error boundary component that catches render errors and shows a user-friendly fallback UI",
    ],
    "csharp-console-app": [
        "Add xUnit unit tests covering each operation: palindrome edge cases (empty, single char, spaces), multiplication table dimensions",
        "Add input validation with descriptive error messages: reject empty strings, non-positive numbers, and excessively long inputs",
        "Add a 'help' menu option that lists all available operations with a one-line description of each",
        "Add structured exception handling: catch specific exception types (FormatException, OverflowException) with user-friendly messages",
        "Add Console.ForegroundColor welcome banner with the app name displayed in ASCII block letters using Console.Write",
        "Add a command history feature: store the last 5 operations and add a 'History' menu item that replays one",
    ],
    "Aziz-ba": [
        "Add a 'What I'm building' section listing the 3 most active projects with one-line descriptions and repo links",
        "Add a skills table organized by category: Data & ML | Cloud & DevOps | Backend | Frontend",
        "Add a 'Learning in public' section with 2-3 bullet points of recent things learned or explored",
        "Update the project table to include a one-line impact/result for each project (e.g. 'R²=0.68 on 100k records')",
        "Add a 'Connect' section with clean icon links to LinkedIn, GitHub, and portfolio site",
        "Improve the README header: add a tagline below the name that summarizes professional identity in one sentence",
    ],
}

PATTERNS = {
    "JavaScript": ["README.md", "package.json", "src/*.js", "*.js", "tests/*.js", "test/*.js", ".github/workflows/*.yml"],
    "Python":     ["README.md", "requirements.txt", "src/*.py", "*.py", "tests/*.py", "test_*.py"],
    "R":          ["README.md", "*.Rmd", "*.R"],
    "Terraform":  ["README.md", "*.tf", "Makefile", ".github/workflows/*.yml"],
    "Groovy":     ["README.md", "Jenkinsfile", "Dockerfile", "*.js", "k8s/*.yaml"],
    "HTML":       ["README.md", "*.html", "*.css", "*.js"],
    "Markdown":   ["README.md", "*.md"],
    "C#":         ["README.md", "*.cs", "*.csproj"],
    "SQL":        ["README.md", "*.py", "*.sql"],
}


# ---------------------------------------------------------------------------
# File helpers
# ---------------------------------------------------------------------------

def run(cmd, cwd=None, check=True):
    return subprocess.run(cmd, cwd=cwd, check=check, capture_output=True, text=True)


def read_file(path, max_lines=250):
    try:
        with open(path) as f:
            lines = f.readlines()
    except (OSError, UnicodeDecodeError):
        return None
    if len(lines) > max_lines:
        lines = lines[:max_lines] + [f"... ({len(lines) - max_lines} more lines not shown)\n"]
    return "".join(lines)


def collect_context(repo_dir, lang):
    key = next((k for k in PATTERNS if k in lang), None)
    patterns = PATTERNS.get(key, ["README.md"])
    snippets, seen = [], set()
    for pat in patterns:
        for path in sorted(glob.glob(os.path.join(repo_dir, pat)))[:4]:
            rel = os.path.relpath(path, repo_dir)
            if rel in seen or os.path.isdir(path) or "node_modules" in rel:
                continue
            content = read_file(path)
            if content:
                seen.add(rel)
                snippets.append(f"=== {rel} ===\n{content}")
            if len(snippets) >= 8:
                return "\n\n".join(snippets), seen
    return "\n\n".join(snippets), seen


# ---------------------------------------------------------------------------
# LLM helpers
# ---------------------------------------------------------------------------

def build_prompt(repo_name, lang, description, context, improvement_type):
    vision = VISIONS.get(repo_name, "a polished, real-world project that showcases professional engineering")
    return f"""You are making a real, meaningful improvement to a developer's GitHub project.

Project: {repo_name} ({lang})
Description: {description}
Long-term vision: {vision}
Task for this commit: {improvement_type}

Current files (read carefully before writing):
{context}

Requirements:
- Make ONE focused but MEANINGFUL change: 5-80 lines, in ONE file shown above (or one new test/utility file).
- The change must be a genuine step toward the long-term vision — not cosmetic or trivial.
- Only state facts visible in the files above. Never invent metrics, timings, data sources, versions, or behavior.
- No placeholders, no TODOs left unimplemented, no mention of AI or automation.
- Code must be syntactically valid and consistent with the existing style.
- Each "search" string must be copied EXACTLY from the file shown, long enough to be unique in that file.
  For a brand-new file, use an empty "search" string and put the whole file content in "replace".

Return ONLY this JSON (no markdown fences, no extra text):
{{"file_path": "path/from/repo/root", "edits": [{{"search": "...", "replace": "..."}}], "commit_message": "type: conventional commit message under 72 chars"}}"""


def call_model(url, token, model, prompt):
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.3,
        "max_tokens": 6000,
        "response_format": {"type": "json_object"},
    }
    for wait in (15, 45, None):
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode(),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "daily-contribution-script",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                status, body = resp.status, resp.read().decode("utf-8", "replace")
            break
        except urllib.error.HTTPError as e:
            if e.code == 400 and "response_format" in payload:
                payload.pop("response_format")
                continue
            if e.code in (500, 502, 503) and wait:
                print(f"  {model}: HTTP {e.code}, retrying in {wait}s")
                time.sleep(wait)
                continue
            raise ValueError(
                f"HTTP {e.code}: {' '.join(e.read().decode('utf-8', 'replace').split())[:400]}"
            )
    try:
        content = json.loads(body)["choices"][0]["message"]["content"]
    except (json.JSONDecodeError, KeyError, IndexError, TypeError):
        raise ValueError(f"API reply not usable (HTTP {status}): {body[:300]!r}")
    if not content:
        raise ValueError(f"model returned empty content: {body[:300]!r}")
    return content


def _list_models(url, token):
    models_url = url.rsplit("/chat/completions", 1)[0] + "/models"
    req = urllib.request.Request(
        models_url,
        headers={"Authorization": f"Bearer {token}", "User-Agent": "daily-contribution-script"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            ids = [m["id"].removeprefix("models/") for m in json.load(resp).get("data", [])]
    except Exception as e:
        print(f"  Could not list models from {url} ({e})")
        return None
    skip = ("embed", "image", "tts", "audio", "live", "vision", "guard",
            "whisper", "veo", "imagen", "omni", "preview")
    return [m for m in ids if not any(s in m.lower() for s in skip)]


def _pick_models(configured, available):
    if available is None:
        return configured
    chosen = [m for m in configured if m in available]
    extra = sorted(
        (m for m in available
         if ("flash" in m or "70b" in m or "versatile" in m or "32768" in m)
         and "lite" not in m and m not in chosen),
        reverse=True,
    )
    return (chosen + extra)[:6] or available[:6]


def get_providers():
    """Return ordered list of (url, token, models) for each available provider."""
    result = []

    groq_key = os.environ.get("GROQ_API_KEY")
    if groq_key:
        avail = _list_models(_GROQ_URL, groq_key)
        models = _pick_models(_GROQ_MODELS, avail)
        result.append((_GROQ_URL, groq_key, models))
        print(f"Groq provider: {', '.join(models)}")

    llm_key = os.environ.get("LLM_API_KEY")
    if llm_key:
        llm_url = os.environ.get("LLM_URL") or _GROQ_URL
        configured = [m.strip() for m in os.environ.get("MODELS", "").split(",") if m.strip()]
        if not configured:
            configured = _GROQ_MODELS
        avail = _list_models(llm_url, llm_key)
        models = _pick_models(configured, avail)
        result.append((llm_url, llm_key, models))
        print(f"Secondary provider ({llm_url}): {', '.join(models)}")

    if not result:
        sys.exit("Missing LLM credentials: set GROQ_API_KEY and/or LLM_API_KEY")

    return result


def parse_json(raw):
    raw = re.sub(r"<(thought|think)>.*?</\1>", "", raw, flags=re.S)
    decoder = json.JSONDecoder()
    for i, ch in enumerate(raw):
        if ch != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(raw, i)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and "file_path" in obj and "edits" in obj:
            return obj
    raise ValueError(f"model answer has no usable JSON: {raw[:300]!r}")


# ---------------------------------------------------------------------------
# Edit / validate / commit
# ---------------------------------------------------------------------------

def apply_edits(repo_dir, result, allowed_files):
    rel = os.path.normpath(result["file_path"].lstrip("/"))
    if rel.startswith("..") or rel.startswith(".git" + os.sep):
        raise ValueError(f"refusing path {rel}")
    full = os.path.join(repo_dir, rel)
    exists = os.path.exists(full)
    if exists and rel not in allowed_files:
        raise ValueError(f"{rel} was not shown to the model")
    content = open(full).read() if exists else ""
    for edit in result["edits"]:
        search, replace = edit["search"], edit["replace"]
        if not search:
            if exists:
                raise ValueError("empty search on an existing file")
            content = replace
        elif content.count(search) != 1:
            raise ValueError(f"search text found {content.count(search)} times in {rel}")
        else:
            content = content.replace(search, replace)
    os.makedirs(os.path.dirname(full) or repo_dir, exist_ok=True)
    with open(full, "w") as f:
        f.write(content)
    return rel


def validate(repo_dir, rel):
    full = os.path.join(repo_dir, rel)
    if rel.endswith(".py"):
        run([sys.executable, "-m", "py_compile", full])
    elif rel.endswith(".js") and "node_modules" not in rel:
        run(["node", "--check", full])
        pkg = os.path.join(repo_dir, "package.json")
        if os.path.exists(pkg) and "test" in json.load(open(pkg)).get("scripts", {}):
            run(["npm", "ci", "--no-audit", "--no-fund"], cwd=repo_dir)
            run(["npm", "test"], cwd=repo_dir)
    elif rel.endswith(".json"):
        json.load(open(full))
    elif rel.endswith(".cs") and shutil.which("dotnet"):
        run(["dotnet", "build", "--no-restore", "-v", "q"], cwd=repo_dir, check=False)
    elif rel.endswith(".tf") and shutil.which("terraform"):
        run(["terraform", "fmt", rel], cwd=repo_dir)
        run(["terraform", "fmt", "-check", "-recursive"], cwd=repo_dir)
        run(["terraform", "init", "-backend=false", "-input=false"], cwd=repo_dir)
        run(["terraform", "validate"], cwd=repo_dir)
        shutil.rmtree(os.path.join(repo_dir, ".terraform"), ignore_errors=True)
        lock = os.path.join(repo_dir, ".terraform.lock.hcl")
        if run(["git", "ls-files", "--error-unmatch", ".terraform.lock.hcl"],
               cwd=repo_dir, check=False).returncode:
            if os.path.exists(lock):
                os.remove(lock)


def summary(line):
    print(line)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write(line + "\n\n")


def attempt(repo_name, lang, description, improvement_type, pat, providers):
    tmpdir = tempfile.mkdtemp()
    try:
        run(["git", "clone", "--depth", "1",
             f"https://{pat}@github.com/{OWNER}/{repo_name}.git", tmpdir])
        context, allowed = collect_context(tmpdir, lang)
        if not context:
            raise ValueError("no readable files found")
        prompt = build_prompt(repo_name, lang, description, context, improvement_type)

        last_err = None
        result = rel = used_model = None

        for url, token, models in providers:
            if result:
                break
            for model in models:
                try:
                    result = parse_json(call_model(url, token, model, prompt))
                    rel = apply_edits(tmpdir, result, allowed)
                    validate(tmpdir, rel)
                    used_model = model
                    break
                except (urllib.error.URLError, ValueError, KeyError,
                        json.JSONDecodeError, subprocess.CalledProcessError, OSError) as e:
                    detail = getattr(e, "stderr", "") or ""
                    last_err = f"{model}: {e} {detail[-300:]}"
                    print(f"  rejected -> {last_err}")
                    run(["git", "checkout", "--", "."], cwd=tmpdir)
                    run(["git", "clean", "-fdq"], cwd=tmpdir)
                    result = None

        if not result or not rel:
            raise RuntimeError(last_err or "all providers exhausted")

        run(["git", "config", "user.name",  "Aziz BENAYED"], cwd=tmpdir)
        run(["git", "config", "user.email", "benayedaziz23@gmail.com"], cwd=tmpdir)
        run(["git", "add", rel], cwd=tmpdir)
        if not run(["git", "diff", "--cached", "--stat"], cwd=tmpdir).stdout.strip():
            raise RuntimeError("model produced no diff")
        msg = result["commit_message"].strip().splitlines()[0][:72]
        run(["git", "commit", "-m", msg], cwd=tmpdir)
        diff = run(["git", "show", "--stat", "--format=", "HEAD"], cwd=tmpdir).stdout

        if os.environ.get("DRY_RUN") == "true":
            full_diff = run(["git", "show", "--format=", "HEAD"], cwd=tmpdir).stdout
            summary(f"DRY RUN (not pushed): `{msg}` → **{repo_name}/{rel}** via `{used_model}`"
                    f"\n```diff\n{full_diff}```")
            return True

        run(["git", "push"], cwd=tmpdir)
        summary(f"Pushed `{msg}` → **{repo_name}/{rel}** via `{used_model}`\n```\n{diff}```")
        return True
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------------------------------------------------------------------------
# GitHub helpers
# ---------------------------------------------------------------------------

def commits_today(pat):
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    url = (f"https://api.github.com/search/commits"
           f"?q=author:{OWNER}+committer-date:{today}&per_page=1")
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {pat}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "daily-contribution-script",
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.load(resp).get("total_count", 0)
    except Exception as e:
        print(f"Could not check today's commits ({e}), contributing anyway")
        return 0


def pat_days_left(pat):
    req = urllib.request.Request(
        "https://api.github.com/user",
        headers={"Authorization": f"Bearer {pat}", "User-Agent": "daily-contribution-script"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.headers.get("github-authentication-token-expiration")
    if not raw:
        return None
    expires = datetime.datetime.strptime(raw.replace(" UTC", ""), "%Y-%m-%d %H:%M:%S")
    return (expires - datetime.datetime.utcnow()).days


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    pat = os.environ.get("GH_PAT")
    if not pat:
        sys.exit("Missing GH_PAT secret")

    try:
        days = pat_days_left(pat)
    except urllib.error.HTTPError as e:
        sys.exit(f"GH_PAT rejected (HTTP {e.code}): expired or revoked — create a new one")
    print(f"GH_PAT expires in: {'never' if days is None else f'{days} days'}")
    pat_warning = days is not None and days < 14

    # Safety cap: don't exceed MAX_COMMITS_PER_DAY
    if os.environ.get("GITHUB_EVENT_NAME") == "schedule":
        done = commits_today(pat)
        if done >= MAX_COMMITS_PER_DAY:
            summary(f"Already {done} commits today (cap={MAX_COMMITS_PER_DAY}), skipping.")
            if pat_warning:
                sys.exit(f"GH_PAT expires in {days} days: renew it")
            return
        print(f"Today so far: {done} commit(s), targeting {COMMITS_PER_RUN} more this run.")

    provs = get_providers()

    # Spread across repos by time-of-day so each run hits different repos
    now = datetime.datetime.now(datetime.timezone.utc)
    start = now.timetuple().tm_yday * 10 + now.hour * 3

    # Allow targeting a specific repo for manual/dry-run testing
    pinned = os.environ.get("REPO")
    if pinned:
        start = next((i for i, r in enumerate(REPOS) if r[0] == pinned), start)

    commits_made = 0
    attempted: set = set()
    i = 0

    while commits_made < COMMITS_PER_RUN and i < len(REPOS):
        idx = (start + i) % len(REPOS)
        repo_name, lang, description = REPOS[idx]
        improvement_type = ""  # set below after repo is known
        i += 1

        if repo_name in attempted:
            continue
        attempted.add(repo_name)

        repo_tasks = ROADMAP.get(repo_name, IMPROVEMENT_TYPES)
        improvement_type = repo_tasks[(start + i - 1) % len(repo_tasks)]

        print(f"\n--- {repo_name} ({commits_made}/{COMMITS_PER_RUN} done) | {improvement_type} ---")
        try:
            if attempt(repo_name, lang, description, improvement_type, pat, provs):
                commits_made += 1
        except Exception as e:
            print(f"  failed: {e}")

    if commits_made == 0:
        summary("No contribution pushed this run: every attempt was rejected.")
        sys.exit(1)

    if pat_warning:
        sys.exit(f"Contributed {commits_made} commit(s), but GH_PAT expires in {days} days: renew it")

    summary(f"Run complete: {commits_made} commit(s) pushed.")


if __name__ == "__main__":
    main()
