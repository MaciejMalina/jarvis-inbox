"""Testy coga Discorda (cogs.skrzynka): obsługa zgłoszeń z HTTP, zapisywanie załączników i przyciski filmu."""

from __future__ import annotations

import asyncio
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import discord

from cogs.skrzynka import PrzyciskFilmu, Skrzynka, WidokFilmu
from inbox.cele import KonfigCelow
from inbox.silnik import KonfigSilnika


class _FakeChannel(discord.abc.Messageable):
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.wyslane: list[str] = []

    async def _get_channel(self) -> Any:
        return self

    async def send(self, content: str = "", **kwargs: Any) -> Any:  # type: ignore[override]
        if self.fail:
            raise RuntimeError("Discord niedostępny")
        self.wyslane.append(content)
        return SimpleNamespace(content=content)


class _FakeAttachment:
    def __init__(self, filename: str, content_type: str, payload: bytes) -> None:
        self.filename = filename
        self.content_type = content_type
        self._payload = payload

    async def save(self, fp: Any) -> None:
        Path(fp).write_bytes(self._payload)


class TestCogSkrzynka(unittest.IsolatedAsyncioTestCase):
    def _zbuduj_cog(self, tmp: Path, kanal: Any) -> Skrzynka:
        bot = SimpleNamespace(get_channel=lambda cid: kanal if cid == 123 else None)
        return Skrzynka(
            bot=bot,  # type: ignore[arg-type]
            channel_id=123,
            owner_id=456,
            db_path=str(tmp / "skrzynka.db"),
            whisper_url="http://whisper.local",
            cfg_celow=KonfigCelow(),
            cfg_silnika=KonfigSilnika(),
        )

    async def test_obsluz_z_http_wysyla_zajawke_i_dziala_mimo_bledu_discorda(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            kanal_ok = _FakeChannel(fail=False)
            cog = self._zbuduj_cog(tmp, kanal_ok)
            try:
                przetworzone: list[tuple[int, Any]] = []

                async def fake_przetworz(zgl_id: int, message: Any) -> None:
                    przetworzone.append((zgl_id, message))

                cog._przetworz_i_odpowiedz = fake_przetworz  # type: ignore[method-assign]

                zgl1 = cog.kolejka.dodaj(
                    "faktura za gaz",
                    zrodlo="app",
                    discord_msg_id="app:11111111-1111-1111-1111-111111111111",
                    pliki=[{"nazwa": "gaz.pdf", "mime": "application/pdf", "sciezka": "/tmp/gaz.pdf"}],
                )
                assert zgl1 is not None
                await cog._obsluz_z_http(zgl1)
                self.assertEqual(len(kanal_ok.wyslane), 1)
                self.assertTrue(kanal_ok.wyslane[0].startswith("📱 „"))
                self.assertEqual(przetworzone[0][0], zgl1)
                self.assertIsNotNone(przetworzone[0][1])

                # Gdy wysłanie na Discorda zawiedzie, przetwarzanie nadal rusza (message=None).
                kanal_err = _FakeChannel(fail=True)
                cog.bot = SimpleNamespace(get_channel=lambda cid: kanal_err)  # type: ignore[assignment]
                zgl2 = cog.kolejka.dodaj(
                    "kup mleko",
                    zrodlo="app",
                    discord_msg_id="app:22222222-2222-2222-2222-222222222222",
                )
                assert zgl2 is not None
                await cog._obsluz_z_http(zgl2)
                self.assertEqual(przetworzone[1], (zgl2, None))
            finally:
                cog.kolejka.zamknij()

    async def test_ponawianie_wolne_zgloszenie_nie_blokuje_i_bez_dubli(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cog = self._zbuduj_cog(Path(tmpdir), _FakeChannel())
            try:
                cog.silnik = SimpleNamespace(cfg=KonfigSilnika())  # type: ignore[assignment]
                ids = [cog.kolejka.dodaj(f"zgłoszenie {i}", zrodlo="app", discord_msg_id=f"app:{i}") for i in range(6)]
                zwolnij = asyncio.Event()
                obsluzone: list[int] = []
                aktywne = maks = 0

                async def fake_obsluz(zgl_id: int, message: Any) -> None:
                    nonlocal aktywne, maks
                    aktywne += 1
                    maks = max(maks, aktywne)
                    obsluzone.append(zgl_id)
                    if zgl_id == ids[0]:
                        await zwolnij.wait()
                    else:
                        await asyncio.sleep(0)
                    aktywne -= 1
                    if zgl_id == ids[1]:
                        raise RuntimeError("awaria")

                cog._obsluz = fake_obsluz  # type: ignore[method-assign]

                petla = asyncio.create_task(cog.ponawianie_kolejki.coro(cog))
                for _ in range(50):
                    await asyncio.sleep(0)
                # Pierwsze wisi, a pozostałe (także po błędzie jednego) i tak przeszły.
                self.assertEqual(sorted(obsluzone), ids)
                self.assertFalse(petla.done())
                self.assertLessEqual(maks, 3)
                # Równoległe wywołanie dla wiszącego zgłoszenia nie przetwarza go drugi raz.
                await cog._przetworz_i_odpowiedz(ids[0], message=None)
                self.assertEqual(obsluzone.count(ids[0]), 1)

                zwolnij.set()
                await petla
            finally:
                cog.kolejka.zamknij()

    async def test_wzmianka_tylko_gdy_zgloszenie_nie_przeszlo(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            kanal = _FakeChannel()
            cog = self._zbuduj_cog(Path(tmpdir), kanal)
            try:
                for status, wzmianka in (("zrobione", False), ("pozniej", False), ("blad", True)):
                    wynik = SimpleNamespace(
                        status=status, kategoria="notatka", komunikat="wynik", cofnij=None, kandydaci=None
                    )
                    cog.silnik = SimpleNamespace(przetworz=AsyncMock(return_value=wynik))  # type: ignore[assignment]
                    zgl = cog.kolejka.dodaj(f"sprawa {status}", zrodlo="app", discord_msg_id=f"app:{status}")
                    assert zgl is not None
                    kanal.wyslane.clear()
                    await cog._przetworz_i_odpowiedz(zgl, message=None)
                    self.assertEqual(any("<@456>" in w for w in kanal.wyslane), wzmianka, status)
            finally:
                cog.kolejka.zamknij()

    async def test_on_message_zapisuje_wszystkie_zalaczniki_na_dysk(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            cog = self._zbuduj_cog(tmp, _FakeChannel())
            try:
                uruchomione: list[Any] = []
                cog._uruchom_w_tle = lambda coro: (uruchomione.append(coro), coro.close())  # type: ignore[method-assign]

                msg = SimpleNamespace(
                    id=987654321,
                    content="dokumenty",
                    author=SimpleNamespace(bot=False, id=456),
                    channel=SimpleNamespace(id=123),
                    flags=SimpleNamespace(voice=False),
                    attachments=[
                        _FakeAttachment("umowa.pdf", "application/pdf", b"%PDF-umowa"),
                        _FakeAttachment("glos.ogg", "audio/ogg", b"OGG-audio"),
                    ],
                    add_reaction=AsyncMock(),
                )

                await cog.on_message(msg)  # type: ignore[arg-type]

                rek = cog.kolejka.pobierz_po_msg("987654321")
                assert rek is not None
                self.assertEqual(len(rek["pliki"]), 2)
                self.assertTrue(Path(rek["pliki"][0]["sciezka"]).read_bytes() == b"%PDF-umowa")
                self.assertNotIn("audio", rek["pliki"][0])
                self.assertTrue(Path(rek["pliki"][1]["sciezka"]).read_bytes() == b"OGG-audio")
                self.assertTrue(rek["pliki"][1]["audio"])
                self.assertEqual(len(uruchomione), 1)
            finally:
                cog.kolejka.zamknij()

    async def test_przycisk_filmu_custom_id_i_widok(self) -> None:
        widok = WidokFilmu(
            42,
            [
                {"tmdb_id": 157336, "tytul": "Interstellar", "rok": 2014},
                {"tmdb_id": 438631, "tytul": "Dune", "rok": 2021},
            ],
        )
        # 2 przyciski filmów + 1 przycisk Odrzuć.
        self.assertEqual(len(widok.children), 3)
        pierwszy = widok.children[0]
        assert isinstance(pierwszy, PrzyciskFilmu)
        self.assertEqual(pierwszy.custom_id, "skrzynka:film:42:157336")
        m = re.match(r"^skrzynka:film:(\d+):(\d+)$", pierwszy.custom_id or "")
        assert m is not None
        odtworzony = await PrzyciskFilmu.from_custom_id(None, None, m)  # type: ignore[arg-type]
        self.assertEqual((odtworzony.zgloszenie_id, odtworzony.tmdb_id), (42, 157336))


if __name__ == "__main__":
    unittest.main()
