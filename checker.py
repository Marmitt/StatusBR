import time

import httpx
from dotenv import load_dotenv

from db import connect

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


def save(results):
    # One transaction: either every result of this run is saved, or none.
    with connect("CHECKER_USER", "CHECKER_PASSWORD") as conn:
        conn.cursor().executemany(
            """
            INSERT INTO checks (url, ok, status_code, response_ms, error)
            VALUES (%(url)s, %(ok)s, %(status_code)s, %(ms)s, %(error)s)
            """,
            results,
        )


if __name__ == "__main__":
    load_dotenv()
    results = [check(url) for url in SITES]
    for r in results:
        print(r)
    save(results)
    print(f"Saved {len(results)} results.")
