import requests
from bs4 import BeautifulSoup

def decode_secret_message(url):
    response = requests.get(url)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")
    coordinates = {}

    for row in soup.find_all("tr")[1:]:
        cells = row.find_all("td")

        if len(cells) == 3:
            x = int(cells[0].get_text(strip=True))
            char = cells[1].get_text(strip=True)
            y = int(cells[2].get_text(strip=True))

            coordinates[(x, y)] = char

    max_x = max(x for x, y in coordinates)
    max_y = max(y for x, y in coordinates)

    for y in range(max_y, -1, -1):
        print("".join(
            coordinates.get((x, y), " ")
            for x in range(max_x + 1)
        ))

url="https://docs.google.com/document/d/e/2PACX-1vSvM5gDlNvt7npYHhp_XfsJvuntUhq184By5xO_pA4b_gCWeXb6dM6ZxwN8rE6S4ghUsCj2VKR21oEP/pub"
# url="https://docs.google.com/document/u/0/d/e/2PACX-1vTMOmshQe8YvaRXi6gEPKKlsC6UpFJSMAk4mQjLm_u1gmHdVVTaeh7nBNFBRlui0sTZ-snGwZM4DBCT/pub?pli=1"
decode_secret_message(url)