"""Verify an archived alert locally with the selected relay's existing verifier."""

MAX_BYTES = 512 * 1024


def read_saved_alert(text, deployment, uid, kind, *, now=None):
    if not isinstance(text, str) or not 0 < len(text) <= MAX_BYTES or len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError("Invalid alert size")
    matches = [agent for agent in deployment.get("agents", [])
               if isinstance(agent, dict) and agent.get("universal_id") == uid]
    if len(matches) != 1 or matches[0].get("name") != kind:
        raise ValueError("Select the original alert relay")

    if kind == "telegram_relay":
        from ..custom_panels.telegram_relay.telegram_relay import decrypt_alert_message
    elif kind == "discord_relay":
        from ..custom_panels.discord_relay.discord_relay import decrypt_alert_message
    elif kind == "email_send":
        from ..custom_panels.email_send.email_send import decrypt_alert_message
    else:
        raise ValueError("Unsupported alert relay")

    signing = deployment.get("certs", {}).get(uid, {}).get("signing", {})
    return decrypt_alert_message(text, matches[0].get("serial"), signing.get("pubkey"),
                                 signing.get("remote_privkey"), now=now)
