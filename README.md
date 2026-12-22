<p align="center">
  <img src="docs/overseer-avatar.jpg" alt="Overseer avatar" width="140" />
</p>

<h1 align="center">Overseer</h1>

<p align="center">
  <strong>Local multi-agent CLI orchestrator</strong> that unifies your existing AI coding subscriptions —
  <strong>Claude Code</strong>, <strong>OpenAI Codex</strong>, and <strong>Google Antigravity</strong>
  (plus a pluggable adapter interface for any other CLI) — into a single terminal session with automatic
  <strong>5h + weekly quota balancing</strong>, <strong>live failover</strong>, and <strong>mandatory cross-review</strong>.
</p>

<p align="center">
  <em>Zero external Python dependencies · 100% standard library · Python 3.10+ · MIT</em>
</p>

<p align="center">
  <img src="docs/overseer-demo.png" alt="Overseer CLI terminal demo showing quota balancing, live activity, and mandatory cross-review" width="100%" />
</p>

---

## Why Overseer?

If you pay for multiple AI coding subscriptions instead of raw API tokens, switching between CLIs by hand breaks your flow:
- One provider hits its 5-hour or weekly cap while another sits idle.
- Switching tools mid-task means losing conversation memory and uncommitted diff context.
- Letting the same model implement *and* review its own code creates blind spots.

Overseer wraps your installed CLIs into one local orchestrator:

1. **5h + Weekly Quota Balancing:** Reads live usage from Claude Code, Codex, and Antigravity, computes a composite `balance_score` combining 5-hour headroom and weekly headroom, and picks the provider with the most breathing room.
2. **Transparent Failover & Recovery:** Keeps unified cross-provider memory in `.overseer/session.json`. If a provider hits a rate limit (`429`) mid-turn, Overseer snapshots uncommitted changes into a recovery patch, builds a compact handover prompt, and resumes seamlessly on the next provider.
3. **Mandatory Cross-Review:** In autonomous loop mode (`overseer continue`), whoever implements a commit **never** reviews it — Overseer commits locally, runs your configured `verify_command` (e.g., `pytest`, `npm test`), dispatches a blind review to a *different* provider, auto-fixes on rejection, and only pushes after tests and review pass.
4. **Natural Chat + Real-Time Steering:**
   - Direct prompts in the REPL use the `chat` role so the agent responds naturally (no rigid task-report boilerplate).
   - While a worker runs, type `/steer <msg>` (or `!<msg>`) to **redirect immediately mid-turn** (cancels the running worker, snapshots any partial work, and restarts with your new direction at highest priority), or type a normal prompt to queue it for the next step.
   - Live commands (`/steer`, `/pause`, `/resume`, `/stop`, `/status`, `/quotas`, `/queue`, `/switch`) work without interrupting your session, and `Ctrl+C` cleanly cancels only the active turn and returns to the prompt.
5. **Readable Live Activity & Responsive UI:** Summarizes raw shell calls into short labels (`Running test suite`, `Checking git diff`, `Inspecting ...`), wraps agent thoughts cleanly, and adapts the banner and single-line spinner to both desktop and narrow mobile terminals.

---

## Installation

Requires Python 3.10+ and at least one supported CLI installed in your `PATH` (`claude`, `codex`, or `agy`).

```bash
# Install with pipx (recommended)
pipx install .

# Or editable install in a virtualenv
pip install -e .
```

Verify your environment:

```bash
overseer doctor
overseer quotas
```

---

## Quick Start

```bash
# Start interactive orchestrator session
overseer

# Run a single prompt directly
overseer "Explain how authentication works in this repo"

# Start continuous autonomous loop (commit -> verify -> cross-review)
overseer continue "Work through docs/plan.md task by task"

# Generate a starter overseer.json in your repo
overseer init
```

### Interactive Commands

| Command | Description |
|---|---|
| `/continue [goal]` | Start continuous autonomous loop with verification and cross-review |
| `/quotas` | Show 5h + weekly quota usage and current routing |
| `/roles` / `/role [name\|auto]` | List or pin specialist profiles (`chat`, `implement`, `review`, `visual`, `explore`, `investigate`) |
| `/switch [claude\|codex\|antigravity\|auto]` | Pin a preferred provider or return to automatic balancing |
| `/decisions` / `/answer <id> <opt>` | View or answer pending human decisions in `.overseer/decisions.json` |
| `/steer <msg>` / `!<msg>` | Redirect the active worker immediately mid-turn (cancels current run, preserves partial work, pivots right away) |
| `/pause` / `/resume` / `/stop` / `/queue` | Control and steer an active run live without killing the session |
| `/status` / `/clear` / `/new` / `/exit` | Inspect state, redraw banner, reset session memory, or exit |

---

## Configuration (`overseer.json`)

Overseer works out of the box with zero configuration. To customize verification, auto-push, quota thresholds, or isolated account directories, add an `overseer.json` (or `.overseer.json`) to your repository root (see [`examples/overseer.json`](examples/overseer.json)):

```json
{
  "project_name": "My Project",
  "state_file": "docs/project-state.md",
  "verify_command": "pytest",
  "default_branch": "main",
  "auto_commit": true,
  "auto_push": false,
  "cross_review": true,
  "five_hour_limit_pct": 80,
  "weekly_limit_pct": 90,
  "providers": {
    "claude": { "enabled": true, "config_dir": "~/.claude" },
    "codex": { "enabled": true, "home_dir": "~/.codex" },
    "antigravity": { "enabled": true }
  },
  "forbidden_email_markers": []
}
```

- **Account isolation:** Set `providers.claude.config_dir`, `providers.codex.home_dir`, or `forbidden_email_markers` (e.g. `["work-domain.com"]`) if you want Overseer to fail closed before touching a repository with the wrong Git identity.
- **Safe defaults:** `auto_push` is `false` by default — enable it explicitly in `overseer.json` or with `--auto-push`.

---

## Plugging in Custom CLI Agents

Any CLI agent can be registered by subclassing `ProviderAdapter` and calling `register_provider`:

```python
from overseer.providers import ProviderAdapter, register_provider

class MyAgentAdapter(ProviderAdapter):
    name = "my-agent"

    def build_command(self, role, prompt_path, out_path, log_path, resume_id=None):
        return ["my-agent-cli", "--prompt-file", str(prompt_path), "--output", str(out_path)]

register_provider("my-agent", MyAgentAdapter)
```

---

## Running Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

---

## License

[MIT](LICENSE)
