"""Keep Harbor's supported OpenCode integration, but enforce its permission rules."""
from harbor.agents.installed.opencode import OpenCode
from harbor.agents.installed.claude_code import ClaudeCode


class ReviewOpenCode(OpenCode):
    async def exec_as_agent(self, environment, command, env=None, cwd=None, timeout_sec=None):
        if "opencode --model=" in command:
            flag = "--dangerously-skip-permissions "
            if command.count(flag) != 1:
                raise RuntimeError("Harbor launch changed; revalidate the read-only adapter before running")
            command = command.replace(flag, "", 1)
            # A fixed session title prevents an unmetered auxiliary model call.
            command = command.replace("run --format=json ", "run --format=json --title ollama-review-eval ", 1)
            env = dict(env or {})
            # A real empty Git root anchors read paths; no fake VCS is needed.
            env.pop("OPENCODE_FAKE_VCS", None)
        return await super().exec_as_agent(environment, command, env=env, cwd=cwd, timeout_sec=timeout_sec)


class ReviewClaudeCode(ClaudeCode):
    async def exec_as_agent(self, environment, command, env=None, cwd=None, timeout_sec=None):
        if "claude --verbose --output-format=stream-json " in command:
            command = command.replace("claude --verbose --output-format=stream-json ",
                "claude --verbose --output-format=stream-json --restricted "
                "--tools Read,Grep,Glob --strict-mcp-config "
                "--setting-sources '' --disable-slash-commands ", 1)
            env = dict(env or {})
            if "ollama.com" in env.get("ANTHROPIC_BASE_URL", ""):
                env["ANTHROPIC_AUTH_TOKEN"] = env.pop("ANTHROPIC_API_KEY", "")
                env["ANTHROPIC_API_KEY"] = ""
            env["DISABLE_PROMPT_CACHING"] = "1"
            env["DISABLE_AUTOUPDATER"] = "1"
            env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
        return await super().exec_as_agent(environment, command, env=env, cwd=cwd, timeout_sec=timeout_sec)
