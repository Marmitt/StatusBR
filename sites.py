# One list for the checker and the web page, so a site is added in one place.
SITES = [
    {"name": "gov.br", "url": "https://www.gov.br"},
    {"name": "Receita Federal", "url": "https://www.gov.br/receitafederal"},
    {"name": "Meu INSS", "url": "https://meu.inss.gov.br"},
    {"name": "Correios", "url": "https://www.correios.com.br"},
    {
        "name": "IBGE, API de localidades",
        "url": "https://servicodados.ibge.gov.br/api/v1/localidades/estados",
    },
]

NAMES = {s["url"]: s["name"] for s in SITES}
