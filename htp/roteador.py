"""Roteador único (ida e volta) baseado em Dijkstra por menor tempo nominal de percurso.

[AUDITORIA - DIMENSÕES] Como o roteador decide se um arco pode entrar na rota:
  1. Nós `Inoperante` (extremos ou intermediários) bloqueiam (`SemRota`).
  2. Terminais que não sejam origem nem destino nunca servem de atalho/passagem.
  3. Compara `comboio.dimensoes_minimas()` (empurrador + 1 chata) com `grafo.limites(arco, sentido)`:
     - Se nem a unidade mínima couber (ex.: calado excedido ou chata larga demais) -> arco bloqueado.
     - Se a unidade mínima couber mas o comboio inteiro não -> arco PERMITIDO (vira desmembramento),
       somando `custo_desmembramento_s` apenas para desempatar rotas alternativas.
"""
from __future__ import annotations

from typing import Optional

import networkx as nx

from .carregador import Grafo
from .frota import Comboio
from .limites import construir_limites
from .modelos import TipoSegmento
from .parametros import Parametros
from .rota import Rota, segmentar
from .velocidade import velocidade_efetiva


class SemRota(Exception):
    """Não existe rota viável para este comboio. `bloqueios` lista `(arco, motivo)` no menor caminho geométrico."""

    def __init__(self, motivo: str, bloqueios: Optional[list[tuple[str, str]]] = None):
        super().__init__(motivo)
        self.motivo = motivo
        self.bloqueios = bloqueios or []


class Roteador:
    def __init__(self, grafo: Grafo, parametros: Optional[Parametros] = None):
        self.grafo = grafo
        self.parametros = parametros or Parametros()

    # ------------------------------------------------------------------------------------------------
    def _terminais_liberados(self, origem: str, destino: str) -> set[str]:
        """Retorna os IDs dos terminais em que o comboio tem permissão de entrar (apenas origem e destino)."""
        n = self.grafo.nos
        return {n[x].estrutura_id for x in (origem, destino) if n[x].estrutura_id
                and self.grafo.estruturas[n[x].estrutura_id].tipo is TipoSegmento.TERMINAL}

    def _motivo_bloqueio(self, u: str, v: str, comboio: Comboio, dim_min, liberados: set[str],
                         extremos: set[str]) -> Optional[str]:
        """None se o arco `u -> v` é transitável (mesmo exigindo desmembrar); senão, o motivo do bloqueio."""
        g = self.grafo
        arco = g.arco_entre(u, v)
        for x in (u, v):
            if g.nos[x].estado == "Inoperante" and x not in extremos:
                return f"nó {x} inoperante"
        if arco.estrutura_id and g.estruturas[arco.estrutura_id].tipo is TipoSegmento.TERMINAL \
                and arco.estrutura_id not in liberados:
            return f"terminal alheio ({arco.estrutura_id}) não é passagem"
        lim = g.limites(arco.nome, g.sentido_corrente(arco.nome, u))
        return lim.explica_recusa(dim_min)

    def _peso(self, comboio: Comboio, dim, dim_min, liberados: set[str], extremos: set[str], carregado):
        """Gera a função de peso exigida por `nx.dijkstra_path`. Retornar `None` exclui a aresta da busca."""
        g, p = self.grafo, self.parametros

        def peso(u, v, d):
            if self._motivo_bloqueio(u, v, comboio, dim_min, liberados, extremos) is not None:
                return None
            arco = g.arcos[d["nome"]]
            lim = g.limites(arco.nome, g.sentido_corrente(arco.nome, u))
            t = arco.extensao_m / velocidade_efetiva(
                comboio, lim, p, carregado, tipo_topologico=arco.tipo_topologico
            ).ms
            return t + (p.custo_desmembramento_s if not lim.admite(dim) else 0.0)
        return peso

    # ------------------------------------------------------------------------------------------------
    def rota(self, origem: str, destino: str, comboio: Comboio, carregado: Optional[bool] = None) -> Rota:
        """Calcula a rota de menor tempo de `origem` a `destino` para `comboio` (carregado ou vazio)."""
        g = self.grafo
        for x in (origem, destino):
            if x not in g.nos:
                raise ValueError(f"Nó inexistente: {x}")
        dim, dim_min = comboio.dimensoes(carregado), comboio.dimensoes_minimas(carregado)
        extremos = {origem, destino}
        for x in extremos:
            if g.nos[x].estado == "Inoperante":
                raise SemRota(f"nó {x} inoperante")
        if origem == destino:
            return Rota([], [origem], dim, dim_min)
        liberados = self._terminais_liberados(origem, destino)
        try:
            caminho = nx.dijkstra_path(g.g, origem, destino, weight=self._peso(comboio, dim, dim_min, liberados, extremos, carregado))
        except nx.NetworkXNoPath:
            raise SemRota(f"sem rota de {origem} a {destino} para este comboio",
                          self._diagnostico(origem, destino, comboio, dim_min, liberados, extremos)) from None
        return Rota(segmentar(g, caminho), caminho, dim, dim_min)

    def _diagnostico(self, origem, destino, comboio, dim_min, liberados, extremos) -> list[tuple[str, str]]:
        """Quando o Dijkstra falha, percorre o menor caminho geométrico listando todos os arcos bloqueantes."""
        g = self.grafo
        caminho = nx.shortest_path(g.g, origem, destino, weight=lambda u, v, d: g.arcos[d["nome"]].extensao_m)
        bloqueios = []
        for u, v in zip(caminho, caminho[1:]):
            m = self._motivo_bloqueio(u, v, comboio, dim_min, liberados, extremos)
            if m:
                bloqueios.append((g.arco_entre(u, v).nome, m))
        return bloqueios

    def pontos_de_desmembramento(self, rota: Rota, dim) -> list[tuple[int, int, str, str]]:
        """Método legado: pontos de espera de estruturas vêm de `eclusa.py`; navegação aberta ainda não tem PE no .gpkg."""
        raise NotImplementedError
