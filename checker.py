import time

import httpx

SITES = [
    "https://www.gov.br",
    "https://www.gov.br/receitafederal",
    "https://meu.inss.gov.br",
    "https://www.correios.com.br",
    "https://servicodados.ibge.gov.br/api/v1/localidades/estados",
]

TIMEOUT_SECONDS = 10
HEADERS = {"User-Agent": "govwatch/0.1 (public uptime monitor)"}


def check(url):
    start = time.perf_counter()
    try:
        response = httpx.get(
            url, timeout=TIMEOUT_SECONDS, follow_redirects=True, headers=HEADERS
        )
        ms = round((time.perf_counter() - start) * 1000)
        return {
            "url": url,
            "ok": response.status_code < 400,
            "status_code": response.status_code,
            "ms": ms,
            "error": None,
        }
    except httpx.HTTPError as e:
        ms = round((time.perf_counter() - start) * 1000)
        return {
            "url": url,
            "ok": False,
            "status_code": None,
            "ms": ms,
            "error": f"{type(e).__name__}: {e}",
        }


if __name__ == "__main__":
    for url in SITES:
        print(check(url))
