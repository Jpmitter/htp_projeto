"""Localiza o gpkg da hidrovia: variável HTP_GPKG, ou o de maior versão em ./dados/, ou a pasta de uploads."""
import os
import re
from pathlib import Path

import pytest

PADRAO = "Hidrovia_Tiete_Parana_preenchido_v*.gpkg"


def _versao(p: Path) -> int:
    m = re.search(r"_v(\d+)\.gpkg$", p.name)
    return int(m.group(1)) if m else -1


def _achar() -> str:
    env = os.environ.get("HTP_GPKG", "")
    if env and Path(env).is_file():
        return env
    for pasta in (Path(__file__).parent.parent / "dados", Path(__file__).parent.parent,
                  Path("/mnt/user-data/uploads")):
        achados = sorted(pasta.glob(PADRAO), key=_versao)
        if achados:
            return str(achados[-1])
    pytest.skip(f"gpkg não encontrado; defina HTP_GPKG ou ponha {PADRAO} em ./dados/")


@pytest.fixture(scope="session")
def caminho_gpkg() -> str:
    return _achar()


@pytest.fixture(scope="session")
def grafo(caminho_gpkg):
    from htp import carregar_grafo
    return carregar_grafo(caminho_gpkg)


@pytest.fixture(scope="session")
def relatorio(grafo):
    from htp import validar
    return validar(grafo)
