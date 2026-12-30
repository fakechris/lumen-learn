"""Student listener. An optional upstream gateway supplies authenticated IDs."""
import os
import re
import secrets


def student_only():
    return "LUMEN_GATEWAY_TOKEN" in os.environ or os.getenv("LUMEN_STUDENT_ONLY") == "1"


def identity(headers):
    """None for local cookies, empty string for denied, otherwise a gateway ID."""
    token = os.getenv("LUMEN_GATEWAY_TOKEN")
    if token is None:
        return None
    sent = headers.get("x-lumen-gateway", "")
    learner = headers.get("x-lumen-learner", "")
    if not token or not secrets.compare_digest(sent.encode(), token.encode()):
        return ""
    return learner if re.fullmatch("[0-9a-f]{32}", learner) else ""


_STUDENT = re.compile(
    r"/api/v1/(?:capabilities|grade|labs/[0-9]+(?:/answer)?|tts|papers/import|mistakes/[0-9]+/(?:drill|check|transfer)|transfer/[0-9]+/submit|exams/[0-9a-f]+/submit"
    r"|courses(?:/[^/]+(?:/(?:study|watch(?:/paper)?|labs|sprint|recall|mastery|profile|exam|papers/analyze|concept_map|cheatsheet"
    r"|sessions/[^/]+(?:/(?:exercises|entry(?:/answer)?|feynman/(?:start|turn|summary)))?))?)?)"
)


def permitted(path):
    if not student_only():
        return True
    if path.startswith("/api/"):
        return bool(_STUDENT.fullmatch(path.rstrip("/")))
    return not path.startswith(("/examples", "/docs", "/redoc", "/openapi.json"))
