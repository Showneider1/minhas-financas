"""Minimização de PII: máscara de e-mail em logs."""

from utils.privacy import mask_email


def test_mask_email_preserves_domain():
    assert mask_email("maria.silva@exemplo.com") == "m***@exemplo.com"


def test_mask_email_handles_invalid_values():
    assert mask_email(None) == "<invalido>"
    assert mask_email("") == "<invalido>"
    assert mask_email("sem-arroba") == "<invalido>"


def test_audit_log_masks_email(monkeypatch):
    import middleware.audit_log as audit_log

    captured = {}
    monkeypatch.setattr(
        audit_log.AuditLog,
        "log_action",
        staticmethod(lambda action, user_id, details: captured.update(details)),
    )

    audit_log.audit_log.log_login(7, "joao@exemplo.com", success=True)

    assert captured["email"] == "j***@exemplo.com"
