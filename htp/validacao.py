"""Validações de integridade do grafo carregado (funções puras: nunca levantam exceção).

Devolve um `RelatorioValidacao` com `erros` (problemas estruturais bloqueantes) e `resumo`
(contagens informativas de auditoria, incluindo `arcos_sem_formacao` para rastreabilidade da v11).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import networkx as nx

from .carregador import Grafo
from .modelos import TipoSegmento


@dataclass
class RelatorioValidacao:
    erros: list[str] = field(default_factory=list)      # Problemas graves que invalidam o .gpkg
    resumo: dict = field(default_factory=dict)          # Contagens informativas (conferidas nos testes)

    @property
    def ok(self) -> bool:
        return not self.erros


def arcos_sem_regra(grafo: Grafo) -> list[str]:
    return [a.nome for a in grafo.arcos.values() if not a.id_regra]


def arcos_sem_formacao(grafo: Grafo) -> list[str]:
    """Arcos sem `Formacoes_Permitidas` (na v11: 10 arcos fora do Apêndice I listados na aba `Trechos_Omissos`)."""
    return [a.nome for a in grafo.arcos.values() if not a.formacoes]


def arcos_extensao_invalida(grafo: Grafo) -> list[str]:
    return [a.nome for a in grafo.arcos.values() if a.extensao_m <= 0]


def componentes_conexos(grafo: Grafo) -> int:
    """Deve ser 1 (toda a hidrovia conectada em um único grafo)."""
    return nx.number_connected_components(grafo.g)


def estruturas_inexistentes(grafo: Grafo) -> list[str]:
    usadas = {a.estrutura_id for a in grafo.arcos.values() if a.estrutura_id} \
        | {n.estrutura_id for n in grafo.nos.values() if n.estrutura_id}
    return sorted(usadas - set(grafo.estruturas))


def terminais_por_tipo(grafo: Grafo) -> dict[str, int]:
    cont: dict[str, int] = {}
    for e in grafo.terminais().values():
        cont[e.tipo_terminal] = cont.get(e.tipo_terminal, 0) + 1
    return cont


def zonas_nao_contiguas(grafo: Grafo) -> list[str]:
    """Verifica se os arcos de cada zona crítica formam um único subgrafo conexo."""
    ruins = []
    for z in grafo.zonas_criticas.values():
        h = nx.Graph()
        for nome in z.arcos:
            a = grafo.arcos[nome]
            h.add_edge(a.pmi, a.pjf)
        if nx.number_connected_components(h) != 1:
            ruins.append(z.id)
    return ruins


def passo_critico_sem_classe_critica(grafo: Grafo) -> list[str]:
    """Informativo: arcos marcados como 'Passo Critico' cuja `Classe_NPCF` não é 'Trecho Crítico'."""
    return [a.nome for a in grafo.arcos.values()
            if a.tipo_topologico == "Passo Critico" and a.classe_npcf != "Trecho Crítico"]


def nos_eclusa_sem_dados(grafo: Grafo) -> list[str]:
    """Nós de eclusa sem objeto `camara` ou sem `comp_util_m`/`larg_util_m`."""
    ruins = []
    for e in grafo.estruturas.values():
        if e.tipo is not TipoSegmento.ECLUSA:
            continue
        for nome in e.nos:
            c = grafo.nos[nome].camara
            if c is None or c.comp_util_m is None or c.larg_util_m is None:
                ruins.append(nome)
    return ruins


def validar(grafo: Grafo) -> RelatorioValidacao:
    """Executa todas as checagens estruturais e monta o dicionário `resumo`."""
    rel = RelatorioValidacao()
    checagens = {
        "arcos sem ID_Regra_NPCF": arcos_sem_regra(grafo),
        "arcos com extensão <= 0": arcos_extensao_invalida(grafo),
        "Estrutura_id inexistente": estruturas_inexistentes(grafo),
        "zonas críticas não contíguas": zonas_nao_contiguas(grafo),
        "nós de eclusa sem dados de câmara": nos_eclusa_sem_dados(grafo),
    }
    for rotulo, lista in checagens.items():
        if lista:
            rel.erros.append(f"{rotulo}: {len(lista)} (ex.: {lista[:3]})")
    if componentes_conexos(grafo) != 1:
        rel.erros.append(f"grafo com {componentes_conexos(grafo)} componentes conexos (esperado 1)")
    if grafo.crs and "31982" not in grafo.crs:
        rel.erros.append(f"CRS inesperado: {grafo.crs} (esperado EPSG:31982)")

    tip = terminais_por_tipo(grafo)
    rel.resumo = {
        "trechos": len(grafo.arcos),
        "nos": len(grafo.nos),
        "componentes": componentes_conexos(grafo),
        "terminais": sum(tip.values()),
        "terminais_por_tipo": tip,
        "nos_eclusa": len(grafo.nos_de_eclusa()),
        "camaras": len({n.camara.id_camara for n in grafo.nos_de_eclusa()}),
        "estruturas": len(grafo.estruturas),
        "zonas_criticas": len(grafo.zonas_criticas),
        "arcos_calado_baixo": len(grafo.arcos_calado_baixo),
        "arcos_sem_formacao": len(arcos_sem_formacao(grafo)),
        "arcos_extrapolados": sum(a.extrapolado for a in grafo.arcos.values()),
        "arcos_calado_nulo": sum(a.envelope.calado_m is None for a in grafo.arcos.values()),
        "nos_estado_vazio": sum(n.estado is None for n in grafo.nos.values()),
        "nos_inoperantes": sum(n.estado == "Inoperante" for n in grafo.nos.values()),
        "passo_critico_sem_classe_critica": len(passo_critico_sem_classe_critica(grafo)),
    }
    return rel
