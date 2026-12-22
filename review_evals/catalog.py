"""Supported model connections and review settings, without embedded prices."""

CANDIDATES = {
    "deepseek-v4.1-flash": {
        "provider": "ollama", "model": "deepseek-v4.1-flash:1017", "effort": "high", "output_tokens": 64000,
    },
    "deepseek-v4.1-flash-1214": {
        "provider": "ollama", "model": "deepseek-v4.1-flash:1214", "effort": "high", "output_tokens": 64000,
    },
    "glm-5.3-flash": {
        "provider": "ollama", "model": "glm-5.3-flash", "effort": "low",
    },
    "kimi-k3.1-pro": {
        "provider": "ollama", "model": "kimi-k3.1-pro", "effort": "low",
    },
    "glm-5.3": {
        "provider": "ollama", "model": "glm-5.3", "effort": "high",
    },
    "glm-5.4": {
        "provider": "ollama", "model": "glm-5.4", "effort": "max",
    },
    "claude-sonnet-5-5": {
        "provider": "anthropic", "model": "claude-sonnet-5-5", "effort": "low",
    },
    "gpt-6.1-sol": {
        "provider": "openai", "model": "gpt-6.1-sol", "effort": "high",
    },
}

PROVIDERS = {
    "ollama": {"base_url": "https://ollama.com/v1", "key_env": "OLLAMA_API_KEY"},
    "anthropic": {"base_url": "https://api.anthropic.com/v1", "key_env": "ANTHROPIC_API_KEY"},
    "openai": {"base_url": "https://api.openai.com/v1", "key_env": "OPENAI_API_KEY"},
}


def initial_config(names, budget):
    if not names or len(set(names)) != len(names):
        raise ValueError("Choose at least one model; duplicate models are not allowed.")
    models = []
    for name in names:
        if name not in CANDIDATES:
            raise ValueError(f"Unknown candidate {name}; run models for the shortlist.")
        candidate = CANDIDATES[name]
        models.append({"id": name, **candidate, **PROVIDERS[candidate["provider"]]})
    return {"schema_version": 1, "budget_usd": budget, "models": models,
            "limits": {"steps": 16, "context_tokens": 64000, "output_tokens": 16000,
                       "timeout_sec": 900}, "repeats": 1}


def validate_config(config):
    import math
    from urllib.parse import urlsplit
    if config.get('workload', 'review') not in ('review', 'bot'):
        raise ValueError('Unknown workload')
    if config.get('workload') == 'bot':
        for model in config.get('models', []):
            if (model.get('provider') != 'ollama' or model.get('auth', 'api-key') != 'api-key'
                    or model.get('base_url') != PROVIDERS['ollama']['base_url']
                    or model.get('key_env') != PROVIDERS['ollama']['key_env']):
                raise ValueError('Bot metering currently supports the hosted Ollama API')
    if config.get("schema_version") != 1:
        raise ValueError("Unsupported config version")
    budget = config.get("budget_usd")
    if not isinstance(budget, (int, float)) or not math.isfinite(budget) or budget <= 0:
        raise ValueError("budget_usd must be a finite positive number")
    if not config.get("models"):
        raise ValueError("Choose at least one model")
    ids = set()
    for model in config["models"]:
        if 'output_tokens' in model and (type(model['output_tokens']) is not int or not 1 <= model['output_tokens'] <= 64000):
            raise ValueError('Model output_tokens must be an integer between 1 and 64000')
        from .common import slug
        slug(model["id"])
        if model["id"] in ids:
            raise ValueError("Duplicate model ID")
        ids.add(model["id"])
        if model["provider"] not in PROVIDERS:
            raise ValueError("Supported providers: ollama, anthropic, openai")
        if model.get("engine", "opencode") not in ("opencode", "claude-code"):
            raise ValueError("Supported engines: opencode, claude-code")
        if model.get("engine") == "claude-code" and model["provider"] == "openai":
            raise ValueError("Direct OpenAI models require OpenCode; Claude Code needs an Anthropic-compatible endpoint")
        if model.get('auth', 'api-key') not in ('api-key', 'claude-code-subscription'):
            raise ValueError('Supported authentication: api-key, claude-code-subscription')
        if model.get('auth') == 'claude-code-subscription':
            if (model.get('engine') != 'claude-code' or model['provider'] != 'anthropic'
                    or model['base_url'] != PROVIDERS['anthropic']['base_url']):
                raise ValueError('Subscription login requires native Claude Code with the Anthropic endpoint')
            if not __import__('re').fullmatch(r'\d+\.\d+\.\d+', model.get('claude_code_version', '')):
                raise ValueError('Record the installed claude_code_version before running')
            if not model['model'].startswith('claude-'):
                raise ValueError('Use a full Claude model ID, not an alias, for pricing and reproducibility')
        url = urlsplit(model["base_url"])
        if url.username or url.password or url.query or url.fragment:
            raise ValueError("Endpoint must not contain credentials, query or fragment")
        if url.scheme != "https" and not (url.scheme == "http" and url.hostname in
                ("localhost", "127.0.0.1", "host.docker.internal")):
            raise ValueError("Use HTTPS or an explicit local endpoint")
        if not model["model"] or any(c.isspace() for c in model["model"]):
            raise ValueError("Invalid model ID")
        if not __import__('re').fullmatch(r"[A-Z][A-Z0-9_]*", model["key_env"]):
            raise ValueError("key_env must name an environment variable, never contain a key")
    for key, maximum in [("steps", 20), ("context_tokens", 200000), ("output_tokens", 64000), ("timeout_sec", 3600)]:
        value = config["limits"][key]
        if type(value) is not int or not (3 if key == 'steps' else 1) <= value <= maximum:
            raise ValueError(f"Invalid limit: {key}")
    if type(config.get("repeats")) is not int or not 1 <= config["repeats"] <= 5:
        raise ValueError("repeats must be between 1 and 5")
    return config


def review_limits(model, limits):
    """A per-model output ceiling overrides the shared limit."""
    return {**limits, **({'output_tokens': model['output_tokens']} if 'output_tokens' in model else {})}
