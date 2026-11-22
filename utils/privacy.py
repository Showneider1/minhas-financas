"""Utilitários de minimização de dados pessoais em logs (LGPD, art. 6º)."""


def mask_email(email: str | None) -> str:
    """Mascara a parte local do e-mail, preservando o domínio para diagnóstico."""
    if not email or "@" not in email:
        return "<invalido>"
    local, domain = email.rsplit("@", 1)
    return f"{local[:1]}***@{domain}"
