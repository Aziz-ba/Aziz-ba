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
    return f"""You are making a real, meaningful improvement to a developer's GitHub project.

Project: {repo_name} ({lang})
Description: {description}
Task: {improvement_type}

Current files (read carefully before writing):
{context}

Requirements:
- Make ONE focused but MEANINGFUL change: 5-80 lines, in ONE file shown above (or one new test/utility file).
- The change must be genuinely useful — a real feature, real test, real fix, or real documentation.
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
        improvement_type = IMPROVEMENT_TYPES[(start + i) % len(IMPROVEMENT_TYPES)]
        i += 1

        if repo_name in attempted:
            continue
        attempted.add(repo_name)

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
