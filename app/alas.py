def sanitize_config_name(value: object) -> str:
    name = str(value or "").strip()
    if name.endswith(".json"):
        name = name[:-5]
    invalid = set('/\\:*?"<>|')
    if not name or name in (".", "..") or any(ch in invalid for ch in name) or "/" in name or "\\" in name or name.startswith("template") or len(name) > 120:
        raise ValueError("invalid config name")
    return name
