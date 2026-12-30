import asyncio
import json
from datetime import datetime

from inbox.nauka import Nauka, PcZajety, czy_poprawka, folder_dla, nazwa_pliku, rozpoznaj


def test_rozpoznaj_polecenia():
    prosba = "Weź znajdź wiecej informacji na temat enovy i jej modułów w internecie i dopisz do notatek co i jak robić"
    assert rozpoznaj(prosba) == ("ucz", prosba)
    assert rozpoznaj("naucz się obsługi modułu CRM w enova")[0] == "ucz"
    assert rozpoznaj("Zapamiętaj: serwis enova ma w poniedziałki wolne") == (
        "zapamietaj", "serwis enova ma w poniedziałki wolne")
    assert rozpoznaj("dodaj do notatek: kupić mleko") == ("zapamietaj", "kupić mleko")
    assert rozpoznaj("jak idzie nauka?") == ("status", "")
    assert rozpoznaj("jak w enovie dodać pracownika?") is None
    assert rozpoznaj("znajdź w moich notatkach hasło do wifi") is None
    assert rozpoznaj("czy pamiętasz o czym rozmawialiśmy?") is None


def test_folder_i_nazwa():
    assert folder_dla("moduły enovy") == "Enova"
    assert folder_dla("co z it w firmie") == "IT"
    assert folder_dla("italia i pizza") == "Notatki-AI"
    assert nazwa_pliku("Kadry i płace: urlopy/L4") == "Kadry i płace urlopy L4.md"


def _nauka(tmp_path, pliki, *, model=None):
    powiadomienia, indeksy = [], []

    async def domyslny_model(wiadomosci, format=None):
        if format:
            return json.dumps({"tematy": [{"nazwa": "CRM", "zapytanie": "enova CRM"},
                                          {"nazwa": "Handel", "zapytanie": "enova handel"}]})
        return "enova moduły" if "zapytanie do wyszukiwarki" in wiadomosci[0]["content"] else "## Do czego służy\n- x [1]"

    async def czytaj(s):
        return (pliki[s], "e1") if s in pliki else None

    async def zapisz(s, tresc, etag):
        assert bool(etag) == (s in pliki)
        pliki[s] = tresc

    async def listuj(folder):
        return [s[len(folder) + 1:] for s in pliki if s.startswith(folder + "/") and "/" not in s[len(folder) + 1:]]

    async def pamiec(fraza):
        return ["lokalny fragment"]

    async def indeksuj():
        indeksy.append(1)

    async def pobierz(adresy):
        return ["tekst strony"] * len(adresy)

    async def powiadom(tekst, wazne):
        powiadomienia.append((tekst, wazne))

    nauka = Nauka(
        model=model or domyslny_model, czytaj=czytaj, zapisz=zapisz, listuj=listuj, pamiec_szukaj=pamiec,
        indeksuj=indeksuj, stan=tmp_path / "nauka.json", nazwa_modelu="m", powiadom=powiadom, pobierz=pobierz,
        szukaj=lambda f: [{"tytul": "Strona", "url": "https://enova.pl/x", "opis": "o"}],
        teraz=lambda: datetime(2026, 12, 30), odstep_s=0,
    )
    return nauka, powiadomienia, indeksy


def test_nauka_dopisuje_tylko_brakujace(tmp_path):
    pliki = {"Enova/Wiedza/Handel.md": "# Handel\n"}
    nauka, powiadomienia, indeksy = _nauka(tmp_path, pliki)

    async def bieg():
        assert "Enova/Wiedza" in nauka.rozpocznij("znajdź moduły enovy i dopisz do notatek")
        assert "poprzedniej" in nauka.rozpocznij("coś innego")
        await nauka._zadanie

    asyncio.run(bieg())
    assert "Niesprawdzone" in pliki["Enova/Wiedza/CRM.md"] and "https://enova.pl/x" in pliki["Enova/Wiedza/CRM.md"]
    assert pliki["Enova/Wiedza/Handel.md"] == "# Handel\n"
    assert nauka.stan()["status"] == "skończone" and indeksy
    assert powiadomienia[0][1] is False and "CRM" in powiadomienia[0][0]


def test_niedostepny_model_przerywa_i_oznacza(tmp_path):
    async def padniety(wiadomosci, format=None):
        raise OSError("serwer śpi")

    nauka, powiadomienia, _ = _nauka(tmp_path, {}, model=padniety)

    async def bieg():
        nauka.rozpocznij("naucz się enovy")
        await nauka._zadanie

    asyncio.run(bieg())
    assert nauka.stan()["status"] == "przerwana"
    assert powiadomienia[0][1] is True


def test_zapamietaj_dopisuje(tmp_path):
    pliki: dict[str, str] = {}
    nauka, _, indeksy = _nauka(tmp_path, pliki)

    async def bieg():
        await nauka.zapamietaj("w enovie seria FV to faktury")
        await nauka.zapamietaj("enova: korekty mają serię KOR")

    asyncio.run(bieg())
    tresc = pliki["Enova/Wiedza/Zapamiętane.md"]
    assert "seria FV" in tresc and "KOR" in tresc and len(indeksy) == 2


def test_plan_ze_spisu_modulow(tmp_path):
    spis = ("# enova365: Faktury\nŹródło: https://enova.pl/moduly-systemu/handel-i-magazyn/faktury/\n\ntekst\n\n"
            "# enova365: Płace\nŹródło: https://enova.pl/moduly-systemu/kadry-place-i-hr/place/\n")
    pliki = {"Enova/enova-strona-moduly-01.md": spis, "Enova/Wiedza/Handel i magazyn.md": "# x"}
    nauka, _, _ = _nauka(tmp_path, pliki)

    async def bieg():
        nauka.rozpocznij("znajdź pozostałe moduły enovy i dopisz do notatek")
        await nauka._zadanie

    asyncio.run(bieg())
    assert nauka.stan()["zrobione"] == ["Kadry, płace i HR"]
    assert "moduly-systemu/kadry-place-i-hr/place/" in pliki["Enova/Wiedza/Kadry, płace i HR.md"]


def test_zapamietaj_na_koncu_i_poprawka():
    assert rozpoznaj("zapamiętaj to") == ("zapamietaj", "")
    assert rozpoznaj("nie, seria korekt to KOR, zapamiętaj") == ("zapamietaj", "nie, seria korekt to KOR")
    assert rozpoznaj("powiedz czemu ludzie nie zapamiętaj") is None
    assert czy_poprawka("Nie, to działa inaczej") and not czy_poprawka("niedziela jest wolna?")


def test_czeka_na_pc_a_potem_bierze_zapas(tmp_path):
    async def zajety(wiadomosci, format=None):
        raise PcZajety()

    pliki = {"Enova/enova-moduly.md": "# enova365: CRM\nŹródło: https://enova.pl/moduly-systemu/moduly/crm/\n"}
    nauka, powiadomienia, _ = _nauka(tmp_path, pliki, model=zajety)

    async def zapasowy(wiadomosci, format=None):
        return "## Do czego służy\n- y"

    nauka.zapas, nauka.co_ile_pc_s, nauka.max_czekania_s = (zapasowy, "maly"), 0, 2

    async def bieg():
        nauka.rozpocznij("naucz się enovy")
        await nauka._zadanie

    asyncio.run(bieg())
    assert "model maly" in pliki["Enova/Wiedza/CRM.md"]
    assert "czeka na PC" in powiadomienia[0][0] and nauka.stan()["status"] == "skończone"
