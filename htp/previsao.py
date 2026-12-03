"""Previsão de chegada (ETA): UMA função unificada para coordenação e zonas críticas.

`prever_chegadas` estima dinamicamente (ao vivo em `env.now`) quando cada comboio em viagem alcançará
uma estrutura (eclusa, ponte, canal) ou uma zona crítica. Centralizar essa estimativa evita duplicação
entre os dois subsistemas que precisam "olhar para frente" no rio:
1. Coordenação (`coordenacao.py`): decide se vale esperar até a janela W por um parceiro em sentido oposto;
2. Zonas críticas (`simulacao.py:_janelas_previstas`): prevê quais comboios de maior prioridade vão
   entrar na zona em breve, permitindo ao comboio de menor prioridade reduzir velocidade ANTES da zona.

Modelo de previsão (atualizado na auditoria — item A1):
- **Parte estrutural (cacheada por segmento em `v.nominais`):**
  * Navegação aberta: `tempo_de_percurso_s`;
  * Eclusa: deslocamentos + `ciclo_s` (inteiro) ou `(2k - 1)` passagens com ciclos + `4(k - 1)` amarrações (desmembrando);
  * Ponte / Canal: `tempo_de_percurso_s` (inteiro) ou `(2k - 1)` travessias + `4(k - 1)` amarrações (desmembrando);
  * Terminal: manobras e carregamento/descarregamento das barcaças quando aplicável.
- **Parte dinâmica — filas ao vivo (NUNCA cacheada, lida de `ctx.eclusas` / `ctx.travessias` em `env.now`):**
  * Soma o tempo restante estimado do ocupante atual + a fila à frente em cada estrutura intermediária.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Optional

from .coordenacao import ViagemAtiva
from .desmembramento import planejar_desmembramento
from .eclusa import GeometriaEclusa, GeometriaTravessia, lado_do_no, oposto
from .frota import Comboio
from .modelos import TipoSegmento
from .rota import Segmento
from .terminal import GeometriaTerminal

if TYPE_CHECKING:
    from .simulacao import Contexto


@dataclass
class Previsao:
    """Previsão de passagem de um comboio (`viagem`) por um segmento-alvo (`seg`, índice `alvo`)."""
    viagem: ViagemAtiva
    alvo: int                 # índice do segmento-alvo em `viagem.rota.segmentos`
    seg: Segmento
    eta_s: float              # segundos, a partir de `env.now`, até ele COMEÇAR o segmento-alvo
    duracao_s: float          # tempo estimado para percorrer o segmento-alvo (duração da janela na zona)


def _ciclo_eclusa_s(ctx: "Contexto", sid: str, geo: GeometriaEclusa) -> float:
    """Retorna o tempo de ciclo de uma eclusa sem instanciar seu processo `_gestor` caso ainda não exista."""
    if sid in ctx.eclusas:
        return ctx.eclusas[sid].ciclo_s
    cfg = ctx.config_eclusas.get(sid)
    if cfg is None:
        return 0.0
    p = ctx.params
    return cfg.tempo_enchimento_s * max(0.0, float(p.eclusa_fator_enchimento)) + geo.n_camaras * (
        p.eclusa_portao_montante_s + p.eclusa_portao_jusante_s
        + p.eclusa_amarracao_montante_s + p.eclusa_amarracao_jusante_s
    )


def tempo_estrutural_segmento_s(ctx: "Contexto", comboio: Comboio, seg: Segmento,
                                carregado: Optional[bool] = None) -> float:
    """Estima o tempo estrutural (sem fila) para `comboio` atravessar `seg`, incluindo ciclos de eclusa,
    desmembramentos (`2k - 1` passagens + amarrações) e operação em terminal."""
    from .simulacao import tempo_de_percurso_s

    car = comboio.carregado if carregado is None else carregado
    if seg.tipo is TipoSegmento.NAVEGACAO or not seg.estrutura_id:
        return tempo_de_percurso_s(ctx, comboio, list(seg.nos), car)

    sid = seg.estrutura_id
    cabe = seg.limites.admite(comboio.dimensoes(car))

    if seg.tipo is TipoSegmento.ECLUSA:
        geo = ctx.eclusas[sid].geo if sid in ctx.eclusas else GeometriaEclusa(ctx.grafo, sid)
        ciclo = _ciclo_eclusa_s(ctx, sid, geo)
        if cabe:
            return tempo_de_percurso_s(ctx, comboio, list(seg.nos), car) + ciclo
        plano = planejar_desmembramento(comboio, seg.limites, seg.sentido, car, sid)
        k = plano.n_grupos()
        entrada, saida = seg.nos[0], seg.nos[-1]
        lado = lado_do_no(ctx.grafo, entrada)
        outro = oposto(lado)
        no_s, no_o = geo.esperas[lado][0], geo.esperas[outro][0]
        t_ent = tempo_de_percurso_s(ctx, comboio, geo.caminho(entrada, no_s), car)
        t_ida = (tempo_de_percurso_s(ctx, comboio, geo.caminho(no_s, geo.cam[lado]), car) + ciclo
                 + tempo_de_percurso_s(ctx, comboio, geo.caminho(geo.cam[lado], geo.cam[outro]), car)
                 + tempo_de_percurso_s(ctx, comboio, geo.caminho(geo.cam[outro], no_o), car))
        t_ret = (tempo_de_percurso_s(ctx, comboio, geo.caminho(no_o, geo.cam[outro]), False) + ciclo
                 + tempo_de_percurso_s(ctx, comboio, geo.caminho(geo.cam[outro], geo.cam[lado]), False)
                 + tempo_de_percurso_s(ctx, comboio, geo.caminho(geo.cam[lado], no_s), False))
        t_sai = tempo_de_percurso_s(ctx, comboio, geo.caminho(no_o, saida), car)
        return t_ent + k * t_ida + (k - 1) * t_ret + 4 * (k - 1) * ctx.params.amarracao_espera_s + t_sai

    if seg.tipo in (TipoSegmento.PONTE, TipoSegmento.CANAL):
        if cabe:
            return tempo_de_percurso_s(ctx, comboio, list(seg.nos), car)
        geo = ctx.travessias[sid].geo if sid in ctx.travessias else GeometriaTravessia(ctx.grafo, sid)
        plano = planejar_desmembramento(comboio, seg.limites, seg.sentido, car, sid)
        k = plano.n_grupos()
        entrada, saida = seg.nos[0], seg.nos[-1]
        lado = lado_do_no(ctx.grafo, entrada)
        outro = oposto(lado)
        no_s, no_o = geo.esperas[lado][0], geo.esperas[outro][0]
        t_ent = tempo_de_percurso_s(ctx, comboio, geo.caminho(entrada, no_s), car)
        t_ida = tempo_de_percurso_s(ctx, comboio, geo.caminho(no_s, no_o), car)
        t_ret = tempo_de_percurso_s(ctx, comboio, geo.caminho(no_o, no_s), False)
        t_sai = tempo_de_percurso_s(ctx, comboio, geo.caminho(no_o, saida), car)
        return t_ent + k * t_ida + (k - 1) * t_ret + 4 * (k - 1) * ctx.params.amarracao_espera_s + t_sai

    # Terminal
    if not car:
        return tempo_de_percurso_s(ctx, comboio, list(seg.nos), False)
    geo = ctx.terminais[sid].geo if sid in ctx.terminais else GeometriaTerminal(ctx.grafo, sid)
    cfg = ctx.config_terminais.get(sid)
    p = ctx.params
    vazao = max(0.01, (cfg.vazao_t_h if cfg else 500.0) * max(0.01, float(p.terminal_fator_vazao)))
    no_esp, berco = geo.esperas[0], geo.bercos[0]
    partindo = seg.nos[0] == geo.terminal
    n_b = len(comboio.chatas())
    ton_prev = comboio.tonelagem_t if (not partindo and comboio.tonelagem_t > 0) else comboio.capacidade_t
    t_op = (ton_prev / vazao) * 3600.0
    t_fixo = n_b * (p.terminal_desamarrar_s + p.terminal_destampar_s + p.terminal_tampar_s) + p.terminal_amarrar_comboio_s
    t_desl = (n_b * tempo_de_percurso_s(ctx, comboio, geo.caminho(no_esp, berco), not partindo)
              + n_b * tempo_de_percurso_s(ctx, comboio, geo.caminho(berco, geo.saida), partindo)
              + max(0, n_b - 1) * tempo_de_percurso_s(ctx, comboio, geo.caminho(geo.saida, no_esp), False))
    return t_op + t_fixo + t_desl


def _nominal(ctx: "Contexto", v: ViagemAtiva, i: int) -> float:
    """Tempo estrutural (s) do segmento `i` da rota de `v`, com cache em `v.nominais`."""
    if i not in v.nominais:
        v.nominais[i] = tempo_estrutural_segmento_s(ctx, v.comboio, v.rota.segmentos[i], v.carregado)
    return v.nominais[i]


def _estrutura_ativa(ctx: "Contexto", seg: Segmento):
    """Devolve a instância ativa de `Eclusa` ou `Travessia` se já criada no `Contexto`; senão `None`."""
    sid = seg.estrutura_id
    if not sid:
        return None
    if seg.tipo is TipoSegmento.ECLUSA:
        return ctx.eclusas.get(sid)
    if seg.tipo in (TipoSegmento.PONTE, TipoSegmento.CANAL):
        return ctx.travessias.get(sid)
    return None


def _fila_ao_vivo_s(ctx: "Contexto", v: ViagemAtiva, i: int) -> float:
    """Lê ao vivo (sem cache) o atraso de fila que `v` encontrará na estrutura do segmento `i`."""
    est = _estrutura_ativa(ctx, v.rota.segmentos[i])
    if est is None:
        return 0.0
    return est.tempo_fila_estimado_s(v.comboio.id, _nominal(ctx, v, i))


def eta_ao_segmento(ctx: "Contexto", v: ViagemAtiva, alvo: int) -> float:
    """Estima ao vivo quantos segundos faltam para `v` começar o segmento `alvo`.

    - Se `alvo <= v.idx`, devolve `0.0` (o comboio já chegou ao segmento-alvo).
    - No segmento atual (`v.idx`): se `v` está esperando na fila de uma estrutura, soma a fila à frente
      + o próprio atendimento; se já está sendo atendido, usa o fim estimado; caso contrário, desconta o
      tempo decorrido desde `v.t_segmento`.
    - Nos segmentos futuros `(v.idx + 1 .. alvo - 1)`: soma o tempo estrutural + a fila ao vivo em cada estrutura.
    """
    if alvo <= v.idx:
        return 0.0
    seg0 = v.rota.segmentos[v.idx]
    est0 = _estrutura_ativa(ctx, seg0)
    if est0 is not None and est0._ocupante_comboio_id == v.comboio.id and est0._ocupante_fim_est_s > 0:
        restante = max(0.0, est0._ocupante_fim_est_s - ctx.env.now)
    elif est0 is not None and (est0.ocupada or any(p.comboio.id == v.comboio.id for p in est0.fila)):
        restante = est0.tempo_fila_estimado_s(v.comboio.id, _nominal(ctx, v, v.idx)) + _nominal(ctx, v, v.idx)
    else:
        restante = max(0.0, _nominal(ctx, v, v.idx) - (ctx.env.now - v.t_segmento))
    return restante + sum(_nominal(ctx, v, i) + _fila_ao_vivo_s(ctx, v, i) for i in range(v.idx + 1, alvo))


def prever_chegadas(ctx: "Contexto", *, estrutura_id: Optional[str] = None, zona_id: Optional[str] = None,
                    excluir: Optional[str] = None, horizonte_s: float = float("inf"),
                    incluir_no_alvo: bool = False) -> list[Previsao]:
    """Lista previsões de todos os comboios em viagem (exceto `excluir`) que vão passar pelo alvo em até `horizonte_s`.

    Parâmetros:
    - `estrutura_id`: filtra segmentos pertencentes a uma estrutura (eclusa/ponte/canal);
    - `zona_id`: filtra segmentos de navegação aberta pertencentes a uma zona crítica (`s.estrutura_id is None`);
    - `excluir`: id do comboio que está fazendo a consulta (para não prever a si mesmo);
    - `horizonte_s`: descarta comboios cujo ETA seja maior que este limite;
    - `incluir_no_alvo`: quando `True` (usado na coordenação), inclui comboios que já estão no segmento-alvo
      (`i == v.idx`, com `eta == 0`) mas ainda estão decidindo se pareiam ou seguem sozinhos.
    """
    saida = []
    for v in ctx.coord.viagens.values():
        if v.comboio.id == excluir:
            continue
        for i, s in enumerate(v.rota.segmentos):
            if i < v.idx or (i == v.idx and not incluir_no_alvo):
                continue
            if estrutura_id is not None and s.estrutura_id == estrutura_id:
                pass
            elif zona_id is not None and s.zona_critica_id == zona_id and s.estrutura_id is None:
                pass
            else:
                continue
            eta = eta_ao_segmento(ctx, v, i)
            if eta <= horizonte_s:
                saida.append(Previsao(v, i, s, eta, _nominal(ctx, v, i)))
            break                                          # considera apenas a primeira passagem futura pelo alvo
    return saida
