"""Cog Discorda obsługujący prywatną Skrzynkę Jarvisa."""

from __future__ import annotations

import asyncio
import logging
import os
import re
from datetime import datetime, time
from pathlib import Path
from typing import Any

import aiohttp
import discord
from discord.ext import commands, tasks

from inbox.cele import STREFA, Cele, KonfigCelow
from inbox.kolejka import Kolejka
from inbox.podsumowanie import (
    GODZINA_DOMYSLNA,
    czy_wyslane,
    parsuj_godzine,
    pora_wysylki,
    zapisz_wyslane,
    zbuduj_podsumowanie,
)
from inbox.serwer import (
    KonfigSerwera,
    SerwerHTTP,
    bezpieczna_nazwa_dysku,
    bezpieczna_nazwa_wyswietlana,
    czy_plik_audio,
)
from inbox.silnik import KonfigSilnika, Silnik, WynikPrzetwarzania, _usun_plik_lokalny

log = logging.getLogger(__name__)

_BEZ_WZMIANEK = discord.AllowedMentions.none()
_ROWNOLEGLE_PONAWIANIE = 3


def _czy_audio(att: discord.Attachment, glosowa: bool) -> bool:
    if glosowa:
        return True
    return czy_plik_audio(att.filename, att.content_type or "")


def _sprawdz_wlasciciela(interaction: discord.Interaction) -> tuple[Skrzynka | None, bool]:
    cog = interaction.client.get_cog("Skrzynka")
    if not isinstance(cog, Skrzynka):
        return None, False
    return cog, interaction.user.id == cog.owner_id


def _skrot_zgloszenia(tekst: str, pliki: list[Any]) -> str:
    czysty = re.sub(r"\s+", " ", tekst or "").strip()
    nazwy = [
        str(p.get("nazwa"))
        for p in (pliki or [])
        if isinstance(p, dict) and p.get("nazwa")
    ]
    if czysty:
        skrot = czysty if len(czysty) <= 180 else czysty[:177].rstrip() + "…"
        if nazwy:
            lista = ", ".join(nazwy[:5])
            if len(nazwy) > 5:
                lista += f" (+{len(nazwy) - 5})"
            return f"{skrot} [{lista}]"
        return skrot
    if nazwy:
        lista = ", ".join(nazwy[:5])
        if len(nazwy) > 5:
            lista += f" (+{len(nazwy) - 5})"
        return lista
    return "zgłoszenie"


class PrzyciskCofnij(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"^skrzynka:cofnij:(\d+)$",
):
    """Trwały przycisk cofnięcia (działa również po restarcie bota)."""

    def __init__(self, zgloszenie_id: int) -> None:
        self.zgloszenie_id = zgloszenie_id
        super().__init__(
            discord.ui.Button(
                label="Cofnij",
                style=discord.ButtonStyle.secondary,
                custom_id=f"skrzynka:cofnij:{zgloszenie_id}",
            )
        )

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Item[Any],
        match: re.Match[str],
        /,
    ) -> PrzyciskCofnij:
        _ = interaction, item
        return cls(int(match.group(1)))

    async def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        _, ok = _sprawdz_wlasciciela(interaction)
        if not ok:
            await interaction.response.send_message("Brak uprawnień.", ephemeral=True)
            return False
        return True

    async def callback(self, interaction: discord.Interaction) -> None:
        cog, ok = _sprawdz_wlasciciela(interaction)
        if not ok or cog is None or cog.silnik is None:
            return
        await interaction.response.defer()
        try:
            cofnieto, komunikat = await cog.silnik.cofnij(self.zgloszenie_id)
        except Exception as exc:
            log.warning("Błąd cofania zgłoszenia #%d: %s", self.zgloszenie_id, exc)
            cofnieto, komunikat = False, f"Nie udało się cofnąć: {exc}"
        tresc_bazowa = interaction.message.content if interaction.message else ""
        if cofnieto:
            nowa_tresc = f"{tresc_bazowa}\n↩️ {komunikat}".strip()
            await interaction.edit_original_response(
                content=nowa_tresc[:2000],
                view=None,
                allowed_mentions=_BEZ_WZMIANEK,
            )
        else:
            nowa_tresc = f"{tresc_bazowa}\n⚠️ {komunikat}".strip()
            await interaction.edit_original_response(
                content=nowa_tresc[:2000],
                allowed_mentions=_BEZ_WZMIANEK,
            )


class PrzyciskWyboru(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"^skrzynka:wybierz:(zadanie|kalendarz|notatka|odrzuc):(\d+)$",
):
    """Trwały przycisk wyboru kategorii przy statusie 'pytanie'."""

    _ETYKIETY = {
        "zadanie": ("Zadanie", discord.ButtonStyle.primary),
        "kalendarz": ("Kalendarz", discord.ButtonStyle.success),
        "notatka": ("Notatka", discord.ButtonStyle.secondary),
        "odrzuc": ("Odrzuć", discord.ButtonStyle.danger),
    }

    def __init__(self, akcja: str, zgloszenie_id: int) -> None:
        self.akcja = akcja
        self.zgloszenie_id = zgloszenie_id
        etykieta, styl = self._ETYKIETY[akcja]
        super().__init__(
            discord.ui.Button(
                label=etykieta,
                style=styl,
                custom_id=f"skrzynka:wybierz:{akcja}:{zgloszenie_id}",
            )
        )

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Item[Any],
        match: re.Match[str],
        /,
    ) -> PrzyciskWyboru:
        _ = interaction, item
        return cls(match.group(1), int(match.group(2)))

    async def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        _, ok = _sprawdz_wlasciciela(interaction)
        if not ok:
            await interaction.response.send_message("Brak uprawnień.", ephemeral=True)
            return False
        return True

    async def callback(self, interaction: discord.Interaction) -> None:
        cog, ok = _sprawdz_wlasciciela(interaction)
        if not ok or cog is None or cog.silnik is None:
            return
        await interaction.response.defer()

        if self.akcja == "odrzuc":
            msg = await cog.silnik.odrzuc(self.zgloszenie_id)
            await interaction.edit_original_response(
                content=msg,
                view=None,
                allowed_mentions=_BEZ_WZMIANEK,
            )
            return

        async def na_budzenie() -> None:
            await interaction.edit_original_response(
                content="Budzę serwer…",
                view=None,
                allowed_mentions=_BEZ_WZMIANEK,
            )

        try:
            wynik = await cog.silnik.zatwierdz(
                self.zgloszenie_id, self.akcja, na_budzenie=na_budzenie
            )
        except Exception as exc:
            log.warning("Błąd zatwierdzania zgłoszenia #%d: %s", self.zgloszenie_id, exc)
            await interaction.edit_original_response(
                content=f"Nie udało się wykonać: {exc}"[:2000],
                allowed_mentions=_BEZ_WZMIANEK,
            )
            return

        widok = WidokCofnij(self.zgloszenie_id) if (wynik.status == "zrobione" and wynik.cofnij) else None
        await interaction.edit_original_response(
            content=wynik.komunikat[:2000],
            view=widok,
            allowed_mentions=_BEZ_WZMIANEK,
        )


class PrzyciskFilmu(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"^skrzynka:film:(\d+):(\d+)$",
):
    """Trwały przycisk wyboru kandydata filmu do dodania w Radarrze."""

    def __init__(
        self,
        zgloszenie_id: int,
        tmdb_id: int,
        tytul: str = "Film",
        rok: int | None = None,
    ) -> None:
        self.zgloszenie_id = zgloszenie_id
        self.tmdb_id = tmdb_id
        etykieta = f"{tytul} ({rok})" if rok else tytul
        if len(etykieta) > 80:
            etykieta = etykieta[:77].rstrip() + "…"
        super().__init__(
            discord.ui.Button(
                label=etykieta,
                style=discord.ButtonStyle.primary,
                custom_id=f"skrzynka:film:{zgloszenie_id}:{tmdb_id}",
            )
        )

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Item[Any],
        match: re.Match[str],
        /,
    ) -> PrzyciskFilmu:
        _ = interaction, item
        return cls(int(match.group(1)), int(match.group(2)))

    async def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        _, ok = _sprawdz_wlasciciela(interaction)
        if not ok:
            await interaction.response.send_message("Brak uprawnień.", ephemeral=True)
            return False
        return True

    async def callback(self, interaction: discord.Interaction) -> None:
        cog, ok = _sprawdz_wlasciciela(interaction)
        if not ok or cog is None or cog.silnik is None:
            return
        await interaction.response.defer()

        async def na_budzenie() -> None:
            await interaction.edit_original_response(
                content="Budzę serwer…",
                view=None,
                allowed_mentions=_BEZ_WZMIANEK,
            )

        try:
            wynik = await cog.silnik.zatwierdz_film(
                self.zgloszenie_id, self.tmdb_id, na_budzenie=na_budzenie
            )
        except Exception as exc:
            log.warning("Błąd dodawania filmu dla zgłoszenia #%d: %s", self.zgloszenie_id, exc)
            await interaction.edit_original_response(
                content=f"Nie udało się dodać filmu: {exc}"[:2000],
                allowed_mentions=_BEZ_WZMIANEK,
            )
            return

        widok = WidokCofnij(self.zgloszenie_id) if (wynik.status == "zrobione" and wynik.cofnij) else None
        await interaction.edit_original_response(
            content=wynik.komunikat[:2000],
            view=widok,
            allowed_mentions=_BEZ_WZMIANEK,
        )


class WidokCofnij(discord.ui.View):
    def __init__(self, zgloszenie_id: int) -> None:
        super().__init__(timeout=None)
        self.add_item(PrzyciskCofnij(zgloszenie_id))


class WidokPytania(discord.ui.View):
    def __init__(self, zgloszenie_id: int) -> None:
        super().__init__(timeout=None)
        for akcja in ("zadanie", "kalendarz", "notatka", "odrzuc"):
            self.add_item(PrzyciskWyboru(akcja, zgloszenie_id))


class WidokFilmu(discord.ui.View):
    def __init__(self, zgloszenie_id: int, kandydaci: list[dict[str, Any]]) -> None:
        super().__init__(timeout=None)
        for k in kandydaci[:3]:
            self.add_item(
                PrzyciskFilmu(
                    zgloszenie_id,
                    int(k["tmdb_id"]),
                    str(k.get("tytul") or "Film"),
                    k.get("rok"),
                )
            )
        self.add_item(PrzyciskWyboru("odrzuc", zgloszenie_id))


class Skrzynka(commands.Cog):
    """Prywatna skrzynka na zgłoszenia tekstowe, głosowe, pliki i wejście HTTP z Androida."""

    def __init__(
        self,
        bot: commands.Bot,
        channel_id: int,
        owner_id: int,
        db_path: str,
        whisper_url: str,
        cfg_celow: KonfigCelow,
        cfg_silnika: KonfigSilnika,
        cfg_serwera: KonfigSerwera | None = None,
        okazje_channel_id: int | None = None,
        podsumowanie_o: time | None = None,
    ) -> None:
        self.bot = bot
        self.channel_id = channel_id
        self.okazje_channel_id = okazje_channel_id or channel_id
        self.owner_id = owner_id
        self.db_path = Path(db_path)
        self.podsumowanie_o = podsumowanie_o  # None = poranne podsumowanie wyłączone
        self._podsumowanie_dzien: Any = None
        self.pliki_dir = self.db_path.parent / "pliki"
        self.whisper_url = whisper_url.rstrip("/")

        self.kolejka = Kolejka(self.db_path)
        self.session: aiohttp.ClientSession | None = None
        self._cfg_celow = cfg_celow
        self._cfg_silnika = cfg_silnika
        self._cfg_serwera = cfg_serwera or KonfigSerwera(
            pliki_dir=self.pliki_dir,
            apk_path=self.db_path.parent / "skrzynka.apk",
            kafelki_path=self.db_path.parent / "kafelki.json",
            panel_url=cfg_celow.panel_url,
            nc_url=cfg_celow.nc_url,
            nc_user=cfg_celow.nc_user,
            nc_pass=cfg_celow.nc_pass,
            pamiec_url=cfg_celow.pamiec_url,
            pamiec_token=cfg_celow.pamiec_token,
            ollama_url=cfg_silnika.ollama_url,
            ollama_model=cfg_silnika.ollama_model,
        )
        self.cele: Cele | None = None
        self.silnik: Silnik | None = None
        self.serwer: SerwerHTTP | None = None
        self._zadania: set[asyncio.Task[Any]] = set()
        self._w_toku: set[int] = set()

    async def cog_load(self) -> None:
        self.session = aiohttp.ClientSession()
        self.cele = Cele(self.session, self._cfg_celow)
        self.silnik = Silnik(self.kolejka, self.cele, self.session, self._cfg_silnika)
        self.serwer = SerwerHTTP(
            self.kolejka,
            self._cfg_serwera,
            on_zgloszenie=self._zgloszenie_z_http,
            session=self.session,
            powiadom_okazje=self._powiadom_okazje,
            powiadom_nauke=self._powiadom_nauke,
        )
        try:
            await self.serwer.uruchom()
        except Exception as exc:
            log.error("Nie udało się uruchomić serwera HTTP Skrzynki: %s", exc)
        self.ponawianie_kolejki.start()
        if self.podsumowanie_o is not None:
            self.poranne_podsumowanie.start()

    async def cog_unload(self) -> None:
        self.ponawianie_kolejki.cancel()
        self.poranne_podsumowanie.cancel()
        if self.serwer is not None:
            await self.serwer.zatrzymaj()
        for t in list(self._zadania):
            t.cancel()
        if self.session is not None and not self.session.closed:
            await self.session.close()
        self.kolejka.zamknij()

    async def _powiadom_okazje(self, tekst: str) -> None:
        """Zbiorcze powiadomienie łowcy okazji; linki w <> nie rozwijają się jako podglądy."""
        kanal = self.bot.get_channel(self.okazje_channel_id)
        if isinstance(kanal, discord.abc.Messageable):
            try:
                await kanal.send(content=tekst[:2000], allowed_mentions=_BEZ_WZMIANEK)
            except Exception as exc:
                log.warning("Nie udało się wysłać powiadomienia o okazjach: %s", exc)

    async def _powiadom_nauke(self, tekst: str, wazne: bool) -> None:
        """Koniec nauki idzie jako zwykły log; wzmianka tylko, gdy się nie udała."""
        kanal = self.bot.get_channel(self.channel_id)
        if not isinstance(kanal, discord.abc.Messageable):
            return
        wzmianki = _BEZ_WZMIANEK
        if wazne:
            tekst = f"<@{self.owner_id}> {tekst}"
            wzmianki = discord.AllowedMentions(
                everyone=False, roles=False, users=[discord.Object(id=self.owner_id)]
            )
        await kanal.send(content=tekst[:2000], allowed_mentions=wzmianki)

    @tasks.loop(minutes=1)
    async def poranne_podsumowanie(self) -> None:
        # Wyjątek zatrzymałby pętlę na dobre, więc tylko go logujemy.
        try:
            await self._sprawdz_podsumowanie(datetime.now(STREFA))
        except Exception as exc:
            log.warning("Błąd porannego podsumowania: %s", exc)

    @poranne_podsumowanie.before_loop
    async def _przed_podsumowaniem(self) -> None:
        await self.bot.wait_until_ready()

    async def _sprawdz_podsumowanie(self, teraz: datetime) -> None:
        """Wysyła podsumowanie najwyżej raz dziennie; pusty dzień też się liczy."""
        if self.podsumowanie_o is None or not pora_wysylki(teraz, self.podsumowanie_o):
            return
        dzien = teraz.date()
        znacznik = self.db_path.parent / "podsumowanie.txt"
        if self._podsumowanie_dzien == dzien or czy_wyslane(znacznik, dzien):
            return
        tresc = zbuduj_podsumowanie(self.kolejka.aktywne(), teraz)
        if tresc is not None:
            kanal = self.bot.get_channel(self.channel_id)
            if not isinstance(kanal, discord.abc.Messageable):
                return
            # Błąd wysyłki leci wyżej - dzień nieoznaczony, ponowimy za minutę.
            await kanal.send(content=tresc, allowed_mentions=_BEZ_WZMIANEK, suppress_embeds=True)
        self._podsumowanie_dzien = dzien
        zapisz_wyslane(znacznik, dzien)

    def _uruchom_w_tle(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._zadania.add(task)
        task.add_done_callback(self._zadania.discard)

    def _zgloszenie_z_http(self, zgl_id: int) -> None:
        """Callback z serwera HTTP — wysyła zajawkę na kanał i odpala przetwarzanie w tle."""
        self._uruchom_w_tle(self._obsluz_z_http(zgl_id))

    async def _obsluz_z_http(self, zgl_id: int) -> None:
        row = self.kolejka.pobierz(zgl_id)
        if row is None:
            return
        skrot = _skrot_zgloszenia(row.get("tekst", ""), row.get("pliki") or [])
        wiadomosc: discord.Message | None = None
        kanal = self.bot.get_channel(self.channel_id)
        if isinstance(kanal, discord.abc.Messageable):
            try:
                wiadomosc = await kanal.send(
                    content=f"📱 „{skrot}”"[:2000],
                    allowed_mentions=_BEZ_WZMIANEK,
                )
            except Exception as exc:
                log.warning("Nie udało się wysłać powiadomienia 📱 na kanał skrzynki: %s", exc)
        # Nawet gdy wysłanie na Discorda się nie uda, przetwarzanie musi ruszyć.
        await self._przetworz_i_odpowiedz(zgl_id, message=wiadomosc)

    @tasks.loop(minutes=2)
    async def ponawianie_kolejki(self) -> None:
        if self.silnik is None:
            return
        zalegle = self.kolejka.do_przetworzenia(max_prob=self.silnik.cfg.max_prob)
        limit = asyncio.Semaphore(_ROWNOLEGLE_PONAWIANIE)

        async def jedno(zgl_id: int) -> None:
            async with limit:
                try:
                    await self._przetworz_i_odpowiedz(zgl_id, message=None)
                except Exception:
                    log.exception("Błąd ponawiania zgłoszenia #%d", zgl_id)

        # Współbieżnie, żeby jedno wolne zgłoszenie nie blokowało reszty; duble odsiewa _w_toku.
        await asyncio.gather(*(jedno(row["id"]) for row in zalegle))

    @ponawianie_kolejki.before_loop
    async def _przed_petla(self) -> None:
        await self.bot.wait_until_ready()

    async def _transkrybuj_audio(
        self,
        sciezka: Path,
        na_budzenie: Any = None,
    ) -> str:
        assert self.session is not None and self.silnik is not None
        await self.silnik.zapewnij_serwer(potrzeba_nc=False, na_budzenie=na_budzenie)
        with sciezka.open("rb") as fh:
            form = aiohttp.FormData()
            form.add_field("audio_file", fh, filename=sciezka.name)
            url = f"{self.whisper_url}/asr?task=transcribe&language=pl&output=txt"
            timeout = aiohttp.ClientTimeout(total=180)
            async with self.session.post(url, data=form, timeout=timeout) as resp:
                resp.raise_for_status()
                return (await resp.text()).strip()

    async def _oznacz_blad(self, row: dict[str, Any]) -> None:
        """Osobna wiadomość ze wzmianką, gdy zgłoszenie ostatecznie nie przeszło.

        Reszta kanału idzie bez wzmianek (log), a edycja wiadomości nie wysyła powiadomienia.
        """
        kanal = self.bot.get_channel(self.channel_id)
        if not isinstance(kanal, discord.abc.Messageable):
            return
        skrot = _skrot_zgloszenia(row.get("tekst", ""), row.get("pliki") or [])
        try:
            await kanal.send(
                content=f"<@{self.owner_id}> ⚠️ Nie przeszło: „{skrot}” — powód wyżej."[:2000],
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, roles=False, users=[discord.Object(id=self.owner_id)]
                ),
            )
        except Exception as exc:
            log.warning("Nie udało się wysłać alertu o błędzie: %s", exc)

    async def _wyslij_lub_edytuj(
        self,
        wiadomosc_zrodlowa: discord.Message | None,
        wiadomosc_odpowiedzi: discord.Message | None,
        discord_msg_id: str | None,
        tresc: str,
        view: discord.ui.View | None = None,
    ) -> discord.Message | None:
        tresc = tresc[:2000]
        if wiadomosc_odpowiedzi is not None:
            try:
                await wiadomosc_odpowiedzi.edit(
                    content=tresc, view=view, allowed_mentions=_BEZ_WZMIANEK
                )
                return wiadomosc_odpowiedzi
            except discord.HTTPException as exc:
                log.warning("Nie udało się zaktualizować odpowiedzi: %s", exc)

        if wiadomosc_zrodlowa is not None:
            try:
                return await wiadomosc_zrodlowa.reply(
                    content=tresc,
                    view=view,
                    mention_author=False,
                    allowed_mentions=_BEZ_WZMIANEK,
                )
            except discord.HTTPException as exc:
                log.warning("Nie udało się odpowiedzieć na wiadomość: %s", exc)
                return None

        kanal = self.bot.get_channel(self.channel_id)
        if isinstance(kanal, discord.abc.Messageable):
            ref = (
                discord.MessageReference(
                    message_id=int(discord_msg_id),
                    channel_id=self.channel_id,
                    fail_if_not_exists=False,
                )
                if discord_msg_id and discord_msg_id.isdigit()
                else None
            )
            try:
                return await kanal.send(
                    content=tresc,
                    view=view,
                    reference=ref,
                    mention_author=False,
                    allowed_mentions=_BEZ_WZMIANEK,
                )
            except discord.HTTPException as exc:
                log.warning("Nie udało się wysłać wiadomości na kanał skrzynki: %s", exc)
        return None

    async def _przetworz_i_odpowiedz(
        self,
        zgl_id: int,
        message: discord.Message | None,
    ) -> None:
        # Budzenie może trwać dłużej niż okres pętli ponawiania - to samo zgłoszenie robimy tylko raz naraz
        # (bez tego druga transkrypcja oznaczałaby wykonane zgłoszenie z powrotem jako "nowe").
        if zgl_id in self._w_toku:
            return
        self._w_toku.add(zgl_id)
        try:
            await self._obsluz(zgl_id, message)
        finally:
            self._w_toku.discard(zgl_id)

    async def _obsluz(
        self,
        zgl_id: int,
        message: discord.Message | None,
    ) -> None:
        if self.silnik is None:
            return
        row = self.kolejka.pobierz(zgl_id)
        if row is None or row["status"] != "nowe":
            return

        odpowiedz_msg: discord.Message | None = None
        transkrypcja: str | None = None

        async def na_budzenie() -> None:
            nonlocal odpowiedz_msg
            # Przy cichym ponawianiu (message=None) nie piszemy o budzeniu co 2 minuty.
            if odpowiedz_msg is None and message is not None:
                odpowiedz_msg = await self._wyslij_lub_edytuj(
                    message, None, row.get("discord_msg_id"), "Budzę serwer…"
                )

        # Transkrypcja wiadomości głosowej / audio (z Discorda i z aplikacji Android).
        pliki = list(row.get("pliki") or [])
        audio_pozycje = [
            p
            for p in pliki
            if isinstance(p, dict)
            and p.get("sciezka")
            and (p.get("audio") or czy_plik_audio(str(p.get("nazwa", "")), str(p.get("mime", ""))))
        ]
        if audio_pozycje:
            teksty_audio: list[str] = []
            try:
                for poz in audio_pozycje:
                    sciezka = Path(poz["sciezka"])
                    if not sciezka.exists():
                        raise FileNotFoundError(f"Brak pliku audio na dysku: {sciezka.name}")
                    txt = await self._transkrybuj_audio(sciezka, na_budzenie=na_budzenie)
                    if txt:
                        teksty_audio.append(txt)
            except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError, OSError) as exc:
                proby, nowy_status = self.kolejka.zapisz_blad_przejsciowy(
                    zgl_id, f"Transkrypcja: {exc}", max_prob=self.silnik.cfg.max_prob
                )
                log.warning("Błąd transkrypcji #%d (próba %d): %s", zgl_id, proby, exc)
                if odpowiedz_msg is not None or nowy_status == "blad":
                    msg_err = (
                        f"Nie udało się rozpoznać nagrania po {proby} próbach: {exc}"
                        if nowy_status == "blad"
                        else f"Chwilowy błąd transkrypcji (próba {proby}), spróbuję ponownie."
                    )
                    await self._wyslij_lub_edytuj(
                        message, odpowiedz_msg, row.get("discord_msg_id"), msg_err
                    )
                if nowy_status == "blad":
                    await self._oznacz_blad(row)
                return

            # Usuń pliki audio dopiero po udanej transkrypcji.
            for poz in audio_pozycje:
                _usun_plik_lokalny(poz.get("sciezka"))
            pozostale_pliki = [p for p in pliki if p not in audio_pozycje]
            transkrypcja = " ".join(teksty_audio).strip()
            bazowy_tekst = (row.get("tekst") or "").strip()
            nowy_tekst = f"{bazowy_tekst}\n{transkrypcja}".strip() if bazowy_tekst else transkrypcja
            self.kolejka.zaktualizuj(zgl_id, tekst=nowy_tekst, pliki=pozostale_pliki)

        wynik: WynikPrzetwarzania | None = await self.silnik.przetworz(
            zgl_id, na_budzenie=na_budzenie
        )
        if wynik is None:
            return

        prefiks = f"🎤 „{transkrypcja}”\n" if transkrypcja else ""
        tresc = f"{prefiks}{wynik.komunikat}"
        if wynik.kategoria == "pytanie" and len(tresc) >= 1900:
            tresc = tresc[:1898].rstrip() + "…"
        widok: discord.ui.View | None = None
        if wynik.status == "zrobione" and wynik.cofnij:
            widok = WidokCofnij(zgl_id)
        elif wynik.status == "pytanie":
            if wynik.kategoria == "film" and wynik.kandydaci:
                widok = WidokFilmu(zgl_id, wynik.kandydaci)
            else:
                widok = WidokPytania(zgl_id)
        elif wynik.status == "nowe" and odpowiedz_msg is None:
            # Błąd przejściowy przy cichym ponawianiu — nie spamuj kanału przy każdej próbie.
            if message is None:
                return

        await self._wyslij_lub_edytuj(
            message, odpowiedz_msg, row.get("discord_msg_id"), tresc, view=widok
        )
        if wynik.status == "blad":
            await self._oznacz_blad(row)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot:
            return
        if message.channel.id != self.channel_id:
            return
        if message.author.id != self.owner_id:
            return

        tekst = (message.content or "").strip()
        if not tekst and not message.attachments:
            return

        # Idempotencja przed zapisem załączników na dysk.
        if self.kolejka.pobierz_po_msg(message.id) is not None:
            return

        glosowa = bool(getattr(message.flags, "voice", False))
        pliki: list[dict[str, Any]] = []
        zrodlo = "tekst"
        katalog_msg = self.pliki_dir / f"dc_{message.id}"

        for idx, att in enumerate(message.attachments):
            mime = (att.content_type or "application/octet-stream").split(";", 1)[0].strip() or "application/octet-stream"
            nazwa_wysw = bezpieczna_nazwa_wyswietlana(att.filename)
            nazwa_lok = f"{idx}_{bezpieczna_nazwa_dysku(att.filename)}"
            katalog_msg.mkdir(parents=True, exist_ok=True)
            sciezka = katalog_msg / nazwa_lok
            try:
                await att.save(sciezka)
            except Exception as exc:
                log.error("Nie udało się pobrać załącznika z wiadomości %s: %s", message.id, exc)
                sciezka.unlink(missing_ok=True)
                continue

            wpis: dict[str, Any] = {
                "nazwa": nazwa_wysw,
                "mime": mime,
                "sciezka": str(sciezka),
            }
            if _czy_audio(att, glosowa):
                wpis["audio"] = True
                zrodlo = "glos"
            elif zrodlo != "glos":
                zrodlo = "plik"
            pliki.append(wpis)

        if not tekst and not pliki:
            return

        zgl_id = self.kolejka.dodaj(
            tekst=tekst,
            zrodlo=zrodlo,
            discord_msg_id=str(message.id),
            pliki=pliki,
        )
        if zgl_id is None:
            return

        try:
            await message.add_reaction("📥")
        except discord.HTTPException:
            pass

        self._uruchom_w_tle(self._przetworz_i_odpowiedz(zgl_id, message))


async def setup(bot: commands.Bot) -> None:
    ch_raw = os.environ.get("DISCORD_CH_INBOX", "").strip()
    if not ch_raw:
        log.info("Brak DISCORD_CH_INBOX — cog Skrzynka nie zostaje załadowany.")
        return

    try:
        channel_id = int(ch_raw)
    except ValueError:
        log.error("Nieprawidłowa wartość DISCORD_CH_INBOX=%r — pomijam cog Skrzynka.", ch_raw)
        return

    okazje_raw = os.environ.get("DISCORD_CH_OKAZJE", "").strip()
    okazje_channel_id = int(okazje_raw) if okazje_raw.isdigit() else None
    if okazje_raw and okazje_channel_id is None:
        log.warning("Nieprawidłowa wartość DISCORD_CH_OKAZJE=%r — okazje idą na kanał skrzynki.", okazje_raw)

    owner_raw = os.environ.get("DISCORD_OWNER_ID", "").strip()
    owner_id = int(owner_raw) if owner_raw.isdigit() else int(bot.owner_id or 0)
    if not owner_id:
        log.warning("Brak DISCORD_OWNER_ID — cog Skrzynka odrzuci wszystkie wiadomości i przyciski.")

    todo_url = os.environ.get("TODO_URL", "")
    panel_url = os.environ.get("PANEL_URL", "")
    panel_token = os.environ.get("PANEL_TOKEN", "").strip()
    ollama_url = os.environ.get("OLLAMA_URL", "")
    ollama_model = os.environ.get("OLLAMA_MODEL", "qwen3.5:4b")
    whisper_url = os.environ.get("WHISPER_URL", "")
    nc_url = os.environ.get("NC_URL", "")
    nc_user = os.environ.get("NC_USER", "")
    nc_pass = os.environ.get("NC_PASS", "")
    notatki_foldery = os.environ.get("NOTATKI_FOLDERY", "")
    paperless_url = os.environ.get("PAPERLESS_URL", "")
    paperless_token = os.environ.get("PAPERLESS_TOKEN", "")
    radarr_url = os.environ.get("RADARR_URL", "")
    radarr_key = os.environ.get("RADARR_KEY", "")
    radarr_profil = os.environ.get("RADARR_PROFIL", "")
    pamiec_url = os.environ.get("PAMIEC_URL", "")
    pamiec_token = os.environ.get("PAMIEC_TOKEN", "")
    db_path = os.environ.get("SKRZYNKA_DB", "data/skrzynka.db")

    ts_login = os.environ.get("SKRZYNKA_TS_LOGIN", "").strip()
    port_raw = os.environ.get("SKRZYNKA_PORT", "8088").strip()
    try:
        port = int(port_raw) if port_raw else 8088
    except ValueError:
        log.warning("Nieprawidłowy SKRZYNKA_PORT=%r — używam domyślnego 8088.", port_raw)
        port = 8088

    db_parent = Path(db_path).parent
    cfg_celow = KonfigCelow(
        todo_url=todo_url,
        panel_url=panel_url,
        nc_url=nc_url,
        nc_user=nc_user,
        nc_pass=nc_pass,
        paperless_url=paperless_url,
        paperless_token=paperless_token,
        radarr_url=radarr_url,
        radarr_key=radarr_key,
        radarr_profil=radarr_profil,
        pamiec_url=pamiec_url,
        pamiec_token=pamiec_token,
    )
    cfg_silnika = KonfigSilnika(
        panel_url=panel_url,
        ollama_url=ollama_url,
        ollama_model=ollama_model,
        nc_url=nc_url,
        paperless_url=paperless_url,
        radarr_url=radarr_url,
        pamiec_url=pamiec_url,
    )
    cfg_serwera = KonfigSerwera(
        pc_url=os.environ.get("SKRZYNKA_PC_URL", "").strip(),
        pc_klucz=os.environ.get("SKRZYNKA_PC_KLUCZ", "").strip(),
        pc_model=os.environ.get("SKRZYNKA_PC_MODEL", "").strip() or "qwen4",
        ts_login=ts_login,
        port=port,
        pliki_dir=db_parent / "pliki",
        apk_path=db_parent / "skrzynka.apk",
        kafelki_path=db_parent / "kafelki.json",
        panel_url=panel_url,
        panel_token=panel_token,
        nc_url=nc_url,
        nc_user=nc_user,
        nc_pass=nc_pass,
        notatki_foldery=notatki_foldery,
        pamiec_url=pamiec_url,
        pamiec_token=pamiec_token,
        ollama_url=ollama_url,
        ollama_model=ollama_model,
        dom_host=os.environ.get("SKRZYNKA_DOM_HOST", "").strip(),
    )

    podsumowanie_o = None
    if os.environ.get("SKRZYNKA_PODSUMOWANIE", "").strip().lower() in ("1", "true", "tak", "on"):
        godz_raw = os.environ.get("SKRZYNKA_PODSUMOWANIE_GODZINA", "").strip()
        podsumowanie_o = parsuj_godzine(godz_raw) or GODZINA_DOMYSLNA
        if godz_raw and parsuj_godzine(godz_raw) is None:
            log.warning("Nieprawidłowa SKRZYNKA_PODSUMOWANIE_GODZINA=%r — używam 07:30.", godz_raw)

    bot.add_dynamic_items(PrzyciskCofnij, PrzyciskWyboru, PrzyciskFilmu)
    await bot.add_cog(
        Skrzynka(
            bot=bot,
            channel_id=channel_id,
            owner_id=owner_id,
            db_path=db_path,
            whisper_url=whisper_url,
            cfg_celow=cfg_celow,
            cfg_silnika=cfg_silnika,
            cfg_serwera=cfg_serwera,
            okazje_channel_id=okazje_channel_id,
            podsumowanie_o=podsumowanie_o,
        )
    )
