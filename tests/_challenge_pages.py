"""Synthetic challenge-page bodies (#354): each holds only the structural marker."""

AWS_NO_HEADER = (
    b'<html><body><div id="challenge-container"></div>'
    b'<script src="https://edge.example.test/x/challenge.js"></script></body></html>'
)
AKAMAI_BM_VERIFY = (
    b'<html><head><meta http-equiv="refresh" '
    b"content=\"0;URL='/page?bm-verify=abc123'\"></head><body></body></html>"
)
AKAMAI_SEC_CPT = b'<html><body><iframe id="sec-cpt-if" src="/x"></iframe></body></html>'
IMPERVA = b'<html><body><div id="interstitial-inprogress"></div></body></html>'
CAPTCHA_FORM = (
    b'<html><body><form method="get" action="/errors/validateCaptcha"></form></body></html>'
)

# marker name -> (status, body, headers)
MARKERS: dict[str, tuple[int, bytes, dict[str, str]]] = {
    "aws_header": (202, b"<html></html>", {"x-amzn-waf-action": "challenge"}),
    "aws_container": (202, AWS_NO_HEADER, {}),
    "akamai_bm": (200, AKAMAI_BM_VERIFY, {}),
    "akamai_sec_cpt": (200, AKAMAI_SEC_CPT, {}),
    "imperva": (200, IMPERVA, {}),
    "captcha_form": (200, CAPTCHA_FORM, {}),
}
