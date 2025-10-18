def render_template(template: str | None, user) -> str | None:
    if not template:
        return None
    first = user.first_name or ""
    username = user.username or ""
    return (template
            .replace("{first_name}", first)
            .replace("{username}", username))
