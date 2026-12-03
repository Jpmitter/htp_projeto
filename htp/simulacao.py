"""Motor de processos SimPy — o coração dinâmico do simulador.

Tudo o que "acontece no tempo" na hidrovia passa por este arquivo:
- `Contexto` / `criar_contexto`: junta o ambiente SimPy (`env`), grafo, roteador, parâmetros, log,
  eclusas, travessias (pontes/canais), zonas críticas, coordenador de empresas, terminais e gerador
  aleatório (`rng` + gancho `ctx.t(...)` para análise estocástica).
- `percorrer_arcos` / `navegar`: avança o comboio arco por arco, aplicando velocidade efetiva e
  registrando cada trecho no `LogEventos`.
- `planejar_zona` / `navegar_zona`: controle por janelas de tempo nas zonas críticas (etapa 7).
- `pareamento_previo` / `executar_par`: cooperação entre comboios da mesma empresa em sentidos
  opostos (etapa 8).
- `operar_eclusa` / `operar_travessia`: filas, pontos de espera, ciclos de câmara, reposicionamento
  em paralelo e desmembramento (etapas 5 e 6).
- `operar_terminal`: operação barcaça a barcaça em terminais com 1 ou mais berços (etapa 9).
- `executar_rota` / `executar_viagem` / `rodar_cenario` / `rodar_entrada`: orquestração de alto nível.

Guia rápido de SimPy para leitura deste módulo:
- Uma função com `yield` em Python é um gerador (generator). No SimPy, um processo é um gerador que
  pausa sempre que faz `yield <evento>` (ex.: `yield env.timeout(120)` pausa 120 segundos simulados;
  `yield pedido.autorizado` pausa até outro processo chamar `pedido.autorizado.succeed()`).
- `yield from outra_funcao(...)` delega a execução para um sub-processo gerador dentro do mesmo
  processo (como chamar uma sub-rotina que também pode dar `yield`).
- `yield ev1 | ev2` espera o PRIMEIRO dos dois eventos disparar (OR lógico — usado para esperar um
  parceiro até o limite da janela W).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import random
from typing import Callable, Optional

import simpy

from .carregador import Grafo
from .desmembramento import planejar_desmembramento
from .eclusa import (ConfigEclusa, Eclusa, GeometriaEclusa, GeometriaTravessia, Pedido, PoliticaEclusagem,
                     PoliticaFIFO, Travessia, config_eclusas_padrao, criar_politica_fila, lado_do_no, oposto)
from .estocastico import PerfilEstocastico
from .frota import Comboio, distribuir_carga
from .log import LogEventos
from .modelos import TipoSegmento
from .parametros import Parametros
from .rota import Rota, Segmento
from .roteador import Roteador
from .velocidade import NO_PARA_MS, Velocidade, velocidade_efetiva
from .coordenacao import Coordenador, Par, Participante
from .previsao import prever_chegadas, tempo_estrutural_segmento_s
from .terminal import (ConfigTerminal, GeometriaTerminal, PedidoTerminal, Terminal, config_terminais_padrao,
                       criar_politica_terminal)
from .zonas import Janela, RegistroZona, eh_duplo_tiete, prioridade


_MAPA_CAMPOS_T = {
    "amarracao_espera": "amarracao_espera_s",
    "terminal_desamarrar": "terminal_desamarrar_s",
    "terminal_destampar": "terminal_destampar_s",
    "terminal_tampar": "terminal_tampar_s",
    "terminal_amarrar_comboio": "terminal_amarrar_comboio_s",
}


# ------------------------------------------------------------------------------------------ contexto da simulação
@dataclass
class Contexto:
    """Estado compartilhado de UMA rodada da simulação.

    Estruturas (`eclusas`, `travessias`, `terminais`, `zonas`) são criadas sob demanda ("lazy")
    na primeira vez que algum comboio passa por elas — assim uma simulação curta em um trecho do rio
    não instancia processos `_gestor` desnecessários para todas as 77 estruturas da hidrovia.
    """
    env: simpy.Environment
    grafo: Grafo
    roteador: Roteador
    params: Parametros
    log: LogEventos
    config_eclusas: dict[str, ConfigEclusa]
    politica_eclusa: PoliticaEclusagem = field(default_factory=PoliticaFIFO)
    politica_travessia: Optional[PoliticaEclusagem] = None
    politica_terminal: Optional[PoliticaEclusagem] = None
    eclusas: dict[str, Eclusa] = field(default_factory=dict)
    travessias: dict[str, Travessia] = field(default_factory=dict)
    zonas: dict[str, RegistroZona] = field(default_factory=dict)
    coord: Coordenador = field(default_factory=Coordenador)
    config_terminais: dict[str, ConfigTerminal] = field(default_factory=dict)
    terminais: dict[str, Terminal] = field(default_factory=dict)
    # Função opcional `(valor_base_s, nome_operacao, rng) -> valor_sorteado_s` e perfil estocástico da planilha.
    amostrador: Optional[Callable[[float, str, random.Random], float]] = None
    estocastico: Optional[PerfilEstocastico] = None
    despachante: Optional[object] = None
    rng: random.Random = field(init=False)

    def __post_init__(self) -> None:
        # Cada Contexto tem seu próprio gerador pseudoaleatório isolado, inicializado com `params.semente`,
        # garantindo reprodutibilidade total em comparações A/B (com vs. sem coordenação).
        self.rng = random.Random(self.params.semente)
        self.coord.escopo = self.params.escopo_coordenacao
        if self.politica_travessia is None:
            self.politica_travessia = criar_politica_fila(self.params.politica_travessia)
        if self.politica_terminal is None:
            self.politica_terminal = criar_politica_terminal(self.params.politica_terminal)

    def zona(self, zona_id: str) -> RegistroZona:
        """Retorna (ou cria na primeira visita) o registro de janelas de uma zona crítica."""
        if zona_id not in self.zonas:
            self.zonas[zona_id] = RegistroZona(self.grafo.zonas_criticas[zona_id])
        return self.zonas[zona_id]

    def t(self, valor_s: float, nome: str = "") -> float:
        """Único ponto por onde passam os tempos de operação.

        - Se `estocastico` estiver ativo (`PerfilEstocastico`), sorteia o parâmetro mapeado;
        - Se `amostrador` customizado foi informado, aplica-o em seguida;
        - No modo determinístico (`estocastico is None` e `amostrador is None`), devolve `valor_s` intacto.
        """
        if self.estocastico is not None and nome in _MAPA_CAMPOS_T:
            valor_s = self.estocastico.amostrar_campo(_MAPA_CAMPOS_T[nome], valor_s, self.rng)
        if self.amostrador is not None:
            valor_s = float(self.amostrador(valor_s, nome, self.rng))
        return max(0.0, float(valor_s))

    def kpis(self, aquecimento_s: Optional[float] = None) -> dict:
        """Calcula os KPIs completos da rodada usando o horizonte real (`env.now`) e o nº real de berços."""
        from .kpis import calcular_kpis
        nb = {eid: term.geo.n_bercos for eid, term in self.terminais.items()}
        bercos_term = {eid: list(term.geo.bercos) for eid, term in self.terminais.items()}
        dem = self.despachante.resumo() if self.despachante is not None else None
        bissexto = bool(getattr(self.despachante, "bissexto", False))
        aq = self.params.aquecimento_s if aquecimento_s is None else float(aquecimento_s)
        nomes = {eid: e.nome or eid for eid, e in self.grafo.estruturas.items()}
        tipos = {eid: e.tipo.value for eid, e in self.grafo.estruturas.items()}
        return calcular_kpis(self.log, horizonte_s=self.env.now, n_bercos=nb, demanda=dem,
                             aquecimento_s=aq, nomes_estruturas=nomes, tipos_estruturas=tipos,
                             bissexto=bissexto, bercos_terminais=bercos_term,
                             until_s=getattr(self, "until_s", None))

    def eclusa(self, estrutura_id: str) -> Eclusa:
        """Retorna (ou cria na primeira visita) a instância `Eclusa` (já iniciando seu `_gestor`)."""
        if estrutura_id not in self.eclusas:
            if estrutura_id not in self.config_eclusas:
                raise KeyError(f"Sem tempos de eclusagem para {estrutura_id}: preencha a aba Eclusas da planilha")
            self.eclusas[estrutura_id] = Eclusa(self.env, GeometriaEclusa(self.grafo, estrutura_id),
                                                self.config_eclusas[estrutura_id], self.politica_eclusa, self)
        return self.eclusas[estrutura_id]

    def travessia(self, estrutura_id: str) -> Travessia:
        """Retorna (ou cria na primeira visita) a instância `Travessia` (ponte ou canal)."""
        if estrutura_id not in self.travessias:
            self.travessias[estrutura_id] = Travessia(self.env, GeometriaTravessia(self.grafo, estrutura_id),
                                                      self.politica_travessia, self)
        return self.travessias[estrutura_id]

    def terminal(self, estrutura_id: str) -> Terminal:
        """Retorna (ou cria na primeira visita) a instância `Terminal` (com seus berços e `_gestor`)."""
        if estrutura_id not in self.terminais:
            if estrutura_id not in self.config_terminais:
                raise KeyError(f"Sem vazão para o terminal {estrutura_id}: preencha a aba Terminais da planilha")
            self.terminais[estrutura_id] = Terminal(
                self.env, GeometriaTerminal(self.grafo, estrutura_id),
                self.config_terminais[estrutura_id], self.politica_terminal, self,
                politica_berco=self.params.politica_berco_terminal,
            )
        return self.terminais[estrutura_id]


def criar_contexto(grafo: Grafo, params: Optional[Parametros] = None,
                   politica_eclusa: Optional[PoliticaEclusagem] = None,
                   config_eclusas: Optional[dict[str, ConfigEclusa]] = None,
                   config_terminais: Optional[dict[str, ConfigTerminal]] = None,
                   amostrador: Optional[Callable[[float, str, random.Random], float]] = None,
                   politica_travessia: Optional[PoliticaEclusagem] = None,
                   politica_terminal: Optional[PoliticaEclusagem] = None,
                   estocastico: Optional[PerfilEstocastico] = None) -> Contexto:
    """Atalho para montar um `Contexto` novo com `simpy.Environment()`, `Roteador` e `LogEventos` limpos."""
    params = params or Parametros()
    return Contexto(simpy.Environment(), grafo, Roteador(grafo, params), params, LogEventos(),
                    config_eclusas if config_eclusas is not None
                    else config_eclusas_padrao(grafo, nivel_inicial=params.eclusa_nivel_inicial),
                    politica_eclusa or criar_politica_fila(params.politica_eclusa),
                    politica_travessia=politica_travessia or criar_politica_fila(params.politica_travessia),
                    politica_terminal=politica_terminal or criar_politica_terminal(params.politica_terminal),
                    config_terminais=config_terminais if config_terminais is not None else config_terminais_padrao(grafo),
                    amostrador=amostrador,
                    estocastico=estocastico)


# ------------------------------------------------------------------------------------------ percurso por arcos
def tempo_de_percurso_s(ctx: Contexto, comboio: Comboio, nos: list[str], carregado: Optional[bool] = None) -> float:
    """Calcula o tempo nominal (sem redução de velocidade) em segundos para percorrer a sequência `nos`.

    Usado por `previsao.py` (ETAs) e por `planejar_zona` / `_janela` (duração de janelas em zonas críticas).
    """
    total = 0.0
    for u, v in zip(nos, nos[1:]):
        arco = ctx.grafo.arco_entre(u, v)
        lim = ctx.grafo.limites(arco.nome, ctx.grafo.sentido_corrente(arco.nome, u))
        total += arco.extensao_m / velocidade_efetiva(
            comboio, lim, ctx.params, carregado, tipo_topologico=arco.tipo_topologico
        ).ms
    return total


def percorrer_arcos(env: simpy.Environment, comboio: Comboio, nos: list[str], ctx: Contexto,
                    carregado: Optional[bool] = None, marco_m: Optional[float] = None,
                    ao_marco: Optional[Callable[[], None]] = None, fator_vel: float = 1.0, *,
                    sortear_vel: bool = False, fator_dist: float = 1.0, **extra):
    """Sub-processo SimPy que desloca `comboio` arco a arco ao longo de `nos`.

    Para cada par consecutivo `(u, v)`:
    1. Obtém o arco físico, o sentido da correnteza (`grafo.sentido_corrente`) e os limites normativos;
    2. Calcula a velocidade efetiva (`min(comboio, gpkg, margem)`); se `fator_vel < 1.0` (desaceleração
       antes de uma zona crítica), reduz a velocidade respeitando o piso `params.vel_min_nos`;
    3. Avança o relógio SimPy por `duracao = extensao_m / vel.ms`;
    4. Atualiza `comboio.posicao_no = v` e registra um evento `percurso_arco` no `LogEventos` com todos
       os campos de auditoria (`limitada_por`, `velocidade_assumida`, `formacao_omissa`, `id_regra_npcf`).

    Mecanismo `marco_m` / `ao_marco`:
    Permite disparar um callback exatamente quando o comboio completa `marco_m` metros dentro do trajeto,
    mesmo que esse ponto caia no MEIO de um arco (divide o `env.timeout` em `t1` antes do marco e
    `duracao - t1` depois). É assim que `operar_eclusa` e `operar_travessia` liberam a estrutura no
    instante exato em que um comboio inteiro cruza o ponto de espera de saída, antes de chegar ao nó `Saida`.
    """
    acumulado, disparou = 0.0, False
    pares = list(zip(nos, nos[1:]))
    eid_extra = extra.get("estrutura_id")
    if (fator_dist == 1.0 and eid_extra and extra.get("fase") != "camara"
            and eid_extra in ctx.grafo.estruturas
            and ctx.grafo.estruturas[eid_extra].tipo is TipoSegmento.ECLUSA):
        fator_dist = ctx.params.fator_distancia_pe_eclusa
    car_ef = comboio.carregado if carregado is None else carregado
    vel_sort = (ctx.estocastico.amostrar_vel_comboio_nos(comboio, ctx.params, car_ef, ctx.rng)
                if sortear_vel and pares and ctx.estocastico is not None else None)
    for idx, (u, v) in enumerate(pares):
        arco = ctx.grafo.arco_entre(u, v)
        lim = ctx.grafo.limites(arco.nome, ctx.grafo.sentido_corrente(arco.nome, u))
        vel = velocidade_efetiva(comboio, lim, ctx.params, carregado, vel_comboio_nos=vel_sort,
                                 tipo_topologico=arco.tipo_topologico)
        if fator_vel < 1.0:                                   # reduz antes de zona crítica, nunca abaixo de vel_min_nos
            reduzida = max(vel.nos * fator_vel, min(ctx.params.vel_min_nos, vel.nos))
            vel = Velocidade(reduzida, "zona_critica" if reduzida < vel.nos else vel.limitada_por, vel.assumida)
        ext_eff = arco.extensao_m * fator_dist
        duracao = ext_eff / vel.ms
        if marco_m is not None and not disparou and acumulado + ext_eff >= marco_m:
            # Divide o arco no ponto exato do marco para chamar `ao_marco()` na hora certa.
            t1 = max(0.0, (marco_m - acumulado) / vel.ms)
            yield env.timeout(t1)
            ao_marco()
            disparou = True
            yield env.timeout(duracao - t1)
        else:
            yield env.timeout(duracao)
        acumulado += ext_eff
        comboio.posicao_no = v
        ctx.log.registrar(env.now, comboio, "percurso_arco", arco.nome, de=u, para=v, extensao_m=arco.extensao_m,
                          duracao_s=duracao, vel_nos=vel.nos, limitada_por=vel.limitada_por,
                          velocidade_assumida=vel.assumida, formacao_omissa=lim.formacao_omissa,
                          id_regra_npcf=arco.id_regra, base_normativa=arco.base_normativa,
                          zona_critica_id=arco.zona_critica_id, **extra)
    # Se o trajeto todo era menor que `marco_m`, garante que o callback dispara ao final.
    if marco_m is not None and not disparou:
        ao_marco()


def _registrar_fim_segmento(ctx: Contexto, env: simpy.Environment, comboio: Comboio, local: str,
                            tipo_segmento: str, duracao_s: float, *, navegacao_livre_s: float = 0.0,
                            espera_zona_s: float = 0.0, fila_s: float = 0.0, espera_parceiro_s: float = 0.0,
                            transposicao_s: float = 0.0, operacao_terminal_s: float = 0.0,
                            camara_s: float = 0.0, desmembrou: bool = False,
                            operacao_terminal: Optional[str] = None) -> None:
    """Registra o fechamento de um segmento da rota com decomposição exata de tempos por viagem."""
    ctx.log.registrar(
        env.now, comboio, "fim_segmento", local,
        viagem_id=comboio.viagem_id, tipo_segmento=tipo_segmento, duracao_s=duracao_s,
        navegacao_livre_s=navegacao_livre_s, espera_zona_s=espera_zona_s, fila_s=fila_s,
        espera_parceiro_s=espera_parceiro_s, transposicao_s=transposicao_s,
        operacao_terminal_s=operacao_terminal_s, camara_s=camara_s, desmembrou=desmembrou,
        operacao_terminal=operacao_terminal,
    )


def navegar(env: simpy.Environment, comboio: Comboio, seg: Segmento, ctx: Contexto, carregado: Optional[bool] = None,
            fator_vel: float = 1.0):
    """Segmento de navegação aberta (`fator_vel < 1.0` quando está reduzindo velocidade antes de uma zona crítica)."""
    t0 = env.now
    yield from percorrer_arcos(env, comboio, list(seg.nos), ctx, carregado, fator_vel=fator_vel, sortear_vel=True)
    dur = env.now - t0
    _registrar_fim_segmento(ctx, env, comboio, seg.arcos[0], "navegacao", dur, navegacao_livre_s=dur)


# ------------------------------------------------------------------------------------------ zonas críticas (etapa 7)
def _janela(ctx: Contexto, comboio: Comboio, seg: Segmento, t_in: float, carregado: Optional[bool], t_reg: float) -> Janela:
    """Monta a `Janela` candidata de `comboio` para o segmento de zona crítica `seg` começando em `t_in`.

    Usa `seg.sentido` (já resolvido a partir de `Sentido_Correnteza` do gpkg v11) com fallback para
    `sentido_por_km` (aba `Rios`), e calcula a prioridade (vazio > descendo > t_reg > comboio.id).
    """
    car = comboio.carregado if carregado is None else carregado
    g = ctx.grafo
    rio = g.arcos[seg.arcos[0]].rio_ramal
    sentido = seg.sentido or g.sentido_por_km(seg.nos[0], seg.nos[-1], rio)
    dur = tempo_de_percurso_s(ctx, comboio, list(seg.nos), carregado)
    return Janela(comboio.id, t_in, t_in + dur, g.sentido_km(seg.nos[0], seg.nos[-1]),
                  prioridade(not car, sentido, t_reg, comboio.id, ctx.params.politica_zona_critica),
                  eh_duplo_tiete(comboio, ctx.params))


def _janelas_previstas(ctx: Contexto, comboio: Comboio, zona: Segmento) -> tuple:
    """Constrói janelas PREVISTAS dos outros comboios que vão chegar à zona em até `janela_zona_s`
    e ainda não registraram sua própria janela. Usa `previsao.prever_chegadas` (mesma base da coordenação)."""
    reg = ctx.zona(zona.zona_critica_id)
    registrados = {w.comboio_id for w in reg.janelas}
    g = ctx.grafo
    saida = []
    for p in prever_chegadas(ctx, zona_id=zona.zona_critica_id, excluir=comboio.id, horizonte_s=ctx.params.janela_zona_s):
        v = p.viagem
        if v.comboio.id in registrados:
            continue
        car = v.comboio.carregado if v.carregado is None else v.carregado
        rio = g.arcos[p.seg.arcos[0]].rio_ramal
        sentido = p.seg.sentido or g.sentido_por_km(p.seg.nos[0], p.seg.nos[-1], rio)
        t_in = ctx.env.now + p.eta_s
        saida.append(Janela(v.comboio.id, t_in, t_in + p.duracao_s, g.sentido_km(p.seg.nos[0], p.seg.nos[-1]),
                            prioridade(not car, sentido, t_in, v.comboio.id, ctx.params.politica_zona_critica),
                            eh_duplo_tiete(v.comboio, ctx.params)))
    return tuple(saida)


def planejar_zona(ctx: Contexto, comboio: Comboio, aprox: Segmento, zona: Segmento,
                  carregado: Optional[bool] = None) -> float:
    """Chamado no início do segmento `aprox` que antecede uma zona crítica `zona`.

    1. Calcula o ETA nominal até a entrada da zona (`env.now + t_aprox`);
    2. Ajusta a janela contra janelas já registradas E janelas previstas (`_janelas_previstas`);
    3. Registra a janela ajustada em `reg`;
    4. Se houve atraso (`j.t_in > eta`), devolve `fator = t_aprox / (j.t_in - env.now) < 1.0` para que
       o comboio navegue mais devagar no trecho de aproximação em vez de chegar cedo e parar.
       (Se o piso `vel_min_nos` impedir absorver todo o atraso, a diferença restante é esperada em `navegar_zona`.)
    """
    env = ctx.env
    reg = ctx.zona(zona.zona_critica_id)
    margem = ctx.params.zona_margem_s
    t_aprox = tempo_de_percurso_s(ctx, comboio, list(aprox.nos), carregado)
    eta = env.now + t_aprox
    # prioridade entre iguais: quem chega primeiro (ETA); o resto vem do vazio e de quem desce
    j = reg.ajustar(_janela(ctx, comboio, zona, eta, carregado, eta), margem, env.now,
                    _janelas_previstas(ctx, comboio, zona))
    reg.registrar(j)
    ctx.log.registrar(env.now, comboio, "janela_zona", zona.zona_critica_id, t_in=j.t_in, t_out=j.t_out,
                      km_dir=j.km_dir, eta_s=eta)
    if j.t_in <= eta + 1e-9:
        return 1.0
    fator = t_aprox / (j.t_in - env.now)
    ctx.log.registrar(env.now, comboio, "reducao_velocidade_zona", zona.zona_critica_id, fator=fator,
                      atraso_previsto_s=j.t_in - eta)
    return fator


def navegar_zona(env: simpy.Environment, comboio: Comboio, seg: Segmento, ctx: Contexto,
                 carregado: Optional[bool] = None):
    """Executa a passagem por uma zona crítica:

    1. Na entrada da zona, revalida a janela contra o estado atual (alguém prioritário pode ter surgido
       ou o piso `vel_min_nos` pode não ter absorvido todo o atraso);
    2. Se `j.t_in > env.now`, aguarda `espera = j.t_in - env.now` na entrada da zona;
    3. Atualiza a janela com o instante real de entrada, percorre os arcos da zona e, ao sair, atualiza
       `t_out` com o instante real de saída (`env.now`) para liberar quem espera atrás.
    """
    t_seg0 = env.now
    esp_zona_s = 0.0
    reg = ctx.zona(seg.zona_critica_id)
    margem = ctx.params.zona_margem_s
    antiga = next((w for w in reg.janelas if w.comboio_id == comboio.id), None)
    t_reg = antiga.prioridade[2] if antiga else env.now
    # Correção B6: reavalia em laço ao acordar da espera, impedindo entrada caso surja conflito novo
    # ou caso um comboio dentro da zona atrase além do previsto.
    while True:
        j = reg.ajustar(_janela(ctx, comboio, seg, env.now, carregado, t_reg), margem, env.now,
                        _janelas_previstas(ctx, comboio, seg))
        if j.t_in <= env.now + 1e-9:
            break
        espera = j.t_in - env.now
        esp_zona_s += espera
        ctx.log.registrar(env.now, comboio, "espera_zona", seg.zona_critica_id, duracao_s=espera)
        reg.registrar(j)
        yield env.timeout(espera)
    j = Janela(j.comboio_id, env.now, env.now + (j.t_out - j.t_in), j.km_dir, j.prioridade, j.duplo)
    reg.registrar(j)
    ctx.log.registrar(env.now, comboio, "entrada_zona", seg.zona_critica_id, t_out_previsto=j.t_out)
    yield from percorrer_arcos(env, comboio, list(seg.nos), ctx, carregado, sortear_vel=True)
    reg.registrar(Janela(j.comboio_id, j.t_in, env.now, j.km_dir, j.prioridade, j.duplo))
    ctx.log.registrar(env.now, comboio, "saida_zona", seg.zona_critica_id)
    dur_z = env.now - t_seg0
    _registrar_fim_segmento(ctx, env, comboio, seg.zona_critica_id, "navegacao", dur_z,
                            navegacao_livre_s=max(0.0, dur_z - esp_zona_s), espera_zona_s=esp_zona_s)


# ------------------------------------------------------------------------------------------ amarração genérica
def amarrar(env: simpy.Environment, comboio: Comboio, ctx: Contexto, estrutura_id: str, n: int, motivo: str, no: str):
    """Executa `n` operações de amarração em ponto de espera (`amarracao_espera_s` cada, padrão 2 min).

    Usado tanto para deixar/pegar grupos de chatas durante o desmembramento quanto para amarrar um
    comboio que precisou entrar na fila de uma estrutura ocupada.
    """
    if n > 0:
        dur = n * ctx.t(ctx.params.amarracao_espera_s, "amarracao_espera")
        ctx.log.registrar(env.now, comboio, "amarracao_fila" if motivo == "amarrar_na_fila" else "amarracao_desmembramento",
                          estrutura_id, motivo=motivo, operacoes=n, no=no, duracao_s=dur)
        yield env.timeout(dur)


def _aguardar_autorizacao_com_promocao(env: simpy.Environment, comboio: Comboio, ctx: Contexto, est, pedido,
                                       no_s: Optional[str], carregado: Optional[bool], amarrar_ao_promover: bool,
                                       lado: Optional[str] = None, **extra):
    """Aguarda `pedido.autorizado`; se o comboio está no ponto de espera secundário, permite promoção
    automática ao ponto de espera principal assim que ele ficar livre. Devolve o `no_s` atualizado."""
    principal = est.geo.esperas[lado][0] if lado is not None else est.geo.esperas[0]
    if no_s is not None and no_s != principal and not pedido.autorizado.triggered:
        ev_prom = est.aguardar_principal(lado) if lado is not None else est.aguardar_principal()
        res = yield pedido.autorizado | ev_prom
        if ev_prom in res and not pedido.autorizado.triggered:
            no_antigo = no_s
            no_s = ev_prom.value
            if hasattr(pedido, "no_espera"):
                pedido.no_espera = no_s
            det = dict(de=no_antigo, para=no_s)
            if lado is not None:
                det["lado"] = lado
            ctx.log.registrar(env.now, comboio, "promocao_espera", est.id, **det)
            yield from percorrer_arcos(env, comboio, est.geo.caminho(no_antigo, no_s), ctx, carregado,
                                       fase="promocao_espera", **extra)
            if amarrar_ao_promover and not pedido.autorizado.triggered:
                yield from amarrar(env, comboio, ctx, est.id, 1, "amarrar_na_fila", no_s)
        else:
            if lado is not None:
                est.cancelar_espera_principal(lado, ev_prom)
                if ev_prom.triggered:
                    est.liberar_espera(lado, ev_prom.value)
            else:
                est.cancelar_espera_principal(ev_prom)
                if ev_prom.triggered:
                    est.liberar_espera(ev_prom.value)
    yield pedido.autorizado
    return no_s


# ------------------------------------------------------------------------------------------ coordenação por empresa (etapa 8)
def pareamento_previo(env: simpy.Environment, comboio: Comboio, seg: Segmento, ctx: Contexto,
                      carregado: Optional[bool], est, lado: str, entrada: str, plano):
    """Protocolo de encontro antes da fila quando `desmembra=True` e `coordenacao_ativa=True`.

    Devolve `(modo, par, no_espera)` em um de 4 desfechos:
    1. `('seguidor', par, no_s)`: já havia um parceiro compatível esperando (`it`). Fecha o `Par`,
       acorda o líder via `it.evento.succeed(par)`, navega até o ponto de espera do seu lado e avisa
       `par.seguidor_pronto.succeed()`. Depois só aguarda `par.concluido`.
    2. `('solo', None, None)`: não há parceiro esperando nem ninguém chegando dentro da janela W.
       Marca `comprometer` (para ninguém esperar por este comboio) e segue no fluxo normal.
    3. `('lider', par, no_s)`: há um parceiro com ETA <= W. Posta uma `Intencao`, vai ao ponto de espera
       e espera `yield it.evento | env.timeout(restante_W)`. Se o parceiro chegou a tempo, este comboio
       vira o líder e executará `executar_par`.
    4. `('solo', None, no_s)`: esperou até W e o parceiro não veio. Retira a intenção, marca `comprometer`
       e segue no fluxo normal (já posicionado no ponto de espera `no_s`).
    """
    coord, geo = ctx.coord, est.geo
    part = Participante(comboio, seg, lado, plano, carregado)
    janela = ctx.params.janela_coordenacao_s
    # Truque SimPy: `timeout(0)` cede a vez no mesmo instante simulado para que todos os comboios que
    # chegaram exatamente no mesmo `t` atualizem `coord.viagens` antes de qualquer um consultar o ETA.
    yield env.timeout(0)           # deixa registrar quem chega no mesmo instante (ninguém ganha por ordem de criação)
    it = coord.parceiro_esperando(seg.estrutura_id, part)
    if it is not None:
        # Caso 1: já tem parceiro esperando -> fechamos o Par e somos o seguidor.
        par = Par(seg.estrutura_id, it.part, part, env.now, env.event(), env.event())
        coord.retirar(seg.estrutura_id, it)
        coord.pares.append(par)
        kl, ks = it.part.plano.n_grupos(), plano.n_grupos()
        ctx.log.registrar(env.now, comboio, "pareamento", seg.estrutura_id, empresa=comboio.empresa,
                          lider=it.part.comboio.id, seguidor=comboio.id, grupos_lider=kl, grupos_seguidor=ks,
                          passagens_com_coordenacao=2 * max(kl, ks), passagens_sem=(2 * kl - 1) + (2 * ks - 1))
        it.evento.succeed(par)
        no_s = est.reservar_espera(lado)
        part.no_origem = no_s
        ctx.log.registrar(env.now, comboio, "chegada_espera", seg.estrutura_id, no=no_s, lado=lado, motivo="parear")
        yield from percorrer_arcos(env, comboio, geo.caminho(entrada, no_s), ctx, carregado, fase="ate_espera",
                                   estrutura_id=seg.estrutura_id)
        par.seguidor_pronto.succeed()
        return "seguidor", par, no_s, 0.0
    # Caso 2: ninguém esperando ainda -> consulta previsão de chegada dentro da janela W.
    eta = coord.eta_do_parceiro(ctx, seg.estrutura_id, part, janela)
    if eta is None:
        coord.comprometer(comboio.id, seg.estrutura_id)
        return "solo", None, None, 0.0
    # Caso 3/4: existe parceiro previsto dentro de W -> posta intenção, vai ao ponto de espera e aguarda.
    it = coord.postar(env, seg.estrutura_id, part)
    no_s = est.reservar_espera(lado)
    part.no_origem = no_s
    ctx.log.registrar(env.now, comboio, "espera_parceiro", seg.estrutura_id, no=no_s, lado=lado, eta_parceiro_s=eta,
                      janela_s=janela)
    yield from percorrer_arcos(env, comboio, geo.caminho(entrada, no_s), ctx, carregado, fase="ate_espera",
                               estrutura_id=seg.estrutura_id)
    t_cheg_pe = env.now
    # Espera OU o parceiro chegar (`it.evento`) OU acabar o tempo restante da janela W (`env.timeout`).
    yield it.evento | env.timeout(max(0.0, it.t_postada + janela - env.now))
    espera_pe_s = max(0.0, env.now - t_cheg_pe)
    if it.evento.triggered:
        ctx.log.registrar(env.now, comboio, "fim_espera_parceiro", seg.estrutura_id, desfecho="pareado",
                          espera_efetiva_s=espera_pe_s, espera_desde_intencao_s=env.now - it.t_postada,
                          viagem_id=comboio.viagem_id)
        return "lider", it.evento.value, no_s, espera_pe_s
    coord.retirar(seg.estrutura_id, it)
    coord.comprometer(comboio.id, seg.estrutura_id)
    ctx.log.registrar(env.now, comboio, "parceiro_nao_veio", seg.estrutura_id, espera_s=env.now - it.t_postada,
                      espera_efetiva_s=espera_pe_s)
    ctx.log.registrar(env.now, comboio, "fim_espera_parceiro", seg.estrutura_id, desfecho="expirado",
                      espera_efetiva_s=espera_pe_s, espera_desde_intencao_s=env.now - it.t_postada,
                      viagem_id=comboio.viagem_id)
    return "solo", None, no_s, espera_pe_s


def _passagem_par(env, ctx, est, tipo, executor: Comboio, seg_ref: Segmento, de: str, para: str, pos: str, destino: str,
                  car: bool, extra: dict, repos: list, carga_de: Optional[str]):
    """Executa UMA passagem (eclusagem ou travessia) dentro do esquema combinado de dois comboios."""
    geo = est.geo
    if tipo == "eclusa":
        yield from percorrer_arcos(env, executor, geo.caminho(pos, geo.cam[de]), ctx, car, fase="aproximacao", **extra)
        t_cam0 = env.now
        if repos[0] is not None:
            yield repos[0]
            repos[0] = None
        if est.nivel != de:
            yield env.process(est.reposicionar(de, executor))
        ctx.log.registrar(env.now, executor, "inicio_eclusagem", seg_ref.estrutura_id, rotulo=f"{executor.id}/p{extra['passagem']}",
                          de=de, para=para, id_regra_npcf=seg_ref.limites.id_regra,
                          base_normativa="; ".join(seg_ref.limites.bases_normativas), retorno_vazio=carga_de is None,
                          carga_de=carga_de)
        dur_ciclo = est.sortear_ciclo_s()
        if extra.get("passagem", 1) >= 2 and ctx.params.eclusa_pipeline_escada_dupla and est.geo.n_camaras == 2:
            dur_ciclo *= 0.5
        yield env.timeout(dur_ciclo)
        est.nivel = para
        est.ciclos += 1
        ctx.log.registrar(env.now, executor, "fim_eclusagem", seg_ref.estrutura_id, rotulo=f"{executor.id}/p{extra['passagem']}",
                          duracao_s=dur_ciclo, nivel=para, retorno_vazio=carga_de is None)
        yield from percorrer_arcos(env, executor, geo.caminho(geo.cam[de], geo.cam[para]), ctx, car, fase="camara", **extra)
        t_cam_s = env.now - t_cam0
        yield from percorrer_arcos(env, executor, geo.caminho(geo.cam[para], destino), ctx, car, fase="ate_espera", **extra)
        return t_cam_s
    else:
        ctx.log.registrar(env.now, executor, "inicio_travessia", seg_ref.estrutura_id, passagem=extra["passagem"], de=de,
                          para=para, retorno_vazio=carga_de is None, carga_de=carga_de,
                          id_regra_npcf=seg_ref.limites.id_regra)
        yield from percorrer_arcos(env, executor, geo.caminho(pos, destino), ctx, car, fase="travessia", **extra)
        ctx.log.registrar(env.now, executor, "fim_travessia", seg_ref.estrutura_id, passagem=extra["passagem"])
        return 0.0


def executar_par(env: simpy.Environment, par: Par, ctx: Contexto, tipo: str, pedido: Pedido):
    """Esquema combinado de dois comboios da mesma empresa em sentidos opostos (rodado pelo líder).

    Notação:
    - `pu` (Up): entra por `jusante` e sobe para `montante`, dividido em `ku` grupos;
    - `pd` (Down): entra por `montante` e desce para `jusante`, dividido em `kd` grupos;
    - `m = max(ku, kd)`.

    Sequência de `2m` passagens alternadas (`j = 1, 2, ..., 2m`):
    - Passagens ÍMPARES (sobe): levam os grupos de `pu` (se `ku < kd`, as ímpares excedentes vão vazias);
    - Passagens PARES (desce): levam os grupos de `pd` (se `kd < ku`, as pares excedentes vão vazias);
    - O empurrador de `pu` executa as `2m - 1` primeiras passagens (subindo e descendo continuamente, terminando
      em `montante`, junto com os grupos de `pu`!), e o empurrador de `pd` executa a última passagem `2m`
      (descendo o último grupo de `pd` e terminando em `jusante`, junto com os grupos de `pd`!).
    - Exemplo para dois Duplo-Tietê (`ku = kd = 2`, `m = 2`, 4 passagens no total):
      p1: `pu` sobe grupo 1 de U -> p2: `pu` desce grupo 1 de D -> p3: `pu` sobe grupo 2 de U -> p4: `pd` desce grupo 2 de D.
      Nenhuma passagem vai vazia!
    """
    est = ctx.eclusa(par.estrutura_id) if tipo == "eclusa" else ctx.travessia(par.estrutura_id)
    geo = est.geo
    pu, pd = (par.lider, par.seguidor) if par.lider.lado == "jusante" else (par.seguidor, par.lider)
    ku, kd = pu.plano.n_grupos(), pd.plano.n_grupos()
    m = max(ku, kd)
    # Correção B1: na eclusa, inicia sempre pelo lado em que a câmara JÁ está nivelada (0 reposicionamentos vazios).
    if tipo == "eclusa" and est.nivel == "montante":
        p1, p2, s1, s2, k1, k2 = pd, pu, "montante", "jusante", kd, ku
    else:
        p1, p2, s1, s2, k1, k2 = pu, pd, "jusante", "montante", ku, kd
    sid = par.estrutura_id
    origem = {p1.comboio.id: p1.no_origem, p2.comboio.id: p2.no_origem}
    dest = {p1.comboio.id: est.reservar_espera(s2), p2.comboio.id: est.reservar_espera(s1)}
    pos = {p1.comboio.id: p1.no_origem, p2.comboio.id: p2.no_origem}
    par.t_inicio_execucao = env.now
    par.tempo_camara_s = 0.0
    # Embrulha `pedido.repos` em lista mutável de 1 elemento para que `_passagem_par` possa zerá-lo após aguardar.
    repos = [pedido.repos]
    ctx.log.registrar(env.now, par.lider.comboio, "desmembra_coordenado", sid, grupos_u=ku, grupos_d=kd,
                      passagens=2 * m, u=pu.comboio.id, d=pd.comboio.id)

    def amarrar_par(n: int, motivo: str, comboio: Comboio, no: str) -> float:
        if n <= 0:
            return 0.0
        dur = n * ctx.t(ctx.params.amarracao_espera_s, "amarracao_espera")
        ctx.log.registrar(env.now, comboio, "amarracao_desmembramento", sid, motivo=motivo, operacoes=n, no=no,
                          duracao_s=dur)
        return dur

    # Passo 1: nos dois lados em paralelo, cada comboio desmembra e deixa seus `k - 1` grupos extras na espera.
    d_u = amarrar_par(ku - 1, "deixar_grupos_no_ponto_de_espera", pu.comboio, pu.no_origem)
    d_d = amarrar_par(kd - 1, "deixar_grupos_no_ponto_de_espera", pd.comboio, pd.no_origem)
    if max(d_u, d_d) > 0:
        yield env.timeout(max(d_u, d_d))

    # Passo 2: laço das `2m` passagens alternadas (`s1 -> s2`, `s2 -> s1`, ...).
    for j in range(1, 2 * m + 1):
        impar = j % 2 == 1
        dono, idx, kdono = (p1, (j + 1) // 2, k1) if impar else (p2, j // 2, k2)
        carregada = idx <= kdono
        executor = p2 if j == 2 * m else p1
        de, para = (s1, s2) if impar else (s2, s1)
        ex_id, dono_id = executor.comboio.id, dono.comboio.id
        extra = dict(estrutura_id=sid, passagem=j, retorno_vazio=not carregada)
        # Correção B3: o estado carregado/vazio pertence ao DONO das chatas transportadas (não ao executor),
        # e o deslocamento `ate_grupo` até as chatas do parceiro é sempre escoteiro (`carregado=False`).
        car = (dono.comboio.carregado if dono.carregado is None else dono.carregado) if carregada else False
        if carregada:
            # Vai escoteiro até onde estão as chatas do `dono`, engata (se já não estiver anexado), atravessa e deixa no destino.
            if pos[ex_id] != origem[dono_id]:
                yield from percorrer_arcos(env, executor.comboio, geo.caminho(pos[ex_id], origem[dono_id]), ctx, False,
                                           fase="ate_grupo", **extra)
            propria = ex_id == dono_id
            anexado = propria and ((dono is p1 and idx == 1) or (dono is p2 and idx == k2 and k2 == m))
            if not anexado:
                yield env.timeout(amarrar_par(1, "pegar_grupo", executor.comboio, origem[dono_id]))
            destino = dest[dono_id]
        else:
            destino = dest[ex_id] if impar or j == 2 * m else origem[ex_id]
        t_cam_p = yield from _passagem_par(env, ctx, est, tipo, executor.comboio, par.lider.seg, de, para, pos[ex_id], destino, car,
                                           extra, repos, dono_id if carregada else None)
        par.tempo_camara_s += t_cam_p
        pos[ex_id] = destino
        executor.comboio.posicao_no = destino
        if carregada:
            ultimo = idx == kdono
            if not (ex_id == dono_id and ultimo):
                yield env.timeout(amarrar_par(1, "deixar_grupo_no_ponto_de_espera", executor.comboio, destino))

    # Passo 3: reagrupamento em paralelo nos dois lados de saída, liberação da estrutura e das esperas.
    d_ru = amarrar_par(ku - 1, "reagrupar_comboio", pu.comboio, dest[pu.comboio.id])
    d_rd = amarrar_par(kd - 1, "reagrupar_comboio", pd.comboio, dest[pd.comboio.id])
    if max(d_ru, d_rd) > 0:
        yield env.timeout(max(d_ru, d_rd))
    for c in (pu, pd):
        ctx.log.registrar(env.now, c.comboio, "reagrupa", sid)
    dur_occ_par = max(0.0, env.now - pedido.t_autorizado)
    if tipo == "eclusa":
        ctx.log.registrar(env.now, par.lider.comboio, "liberou_eclusa", sid, desmembrou=True, coordenado=True,
                          duracao_ocupacao_s=dur_occ_par, tempo_camara_s=par.tempo_camara_s,
                          tempo_deslocamento_pe_s=max(0.0, dur_occ_par - par.tempo_camara_s))
    else:
        ctx.log.registrar(env.now, par.lider.comboio, "liberou_travessia", sid, desmembrou=True, coordenado=True,
                          duracao_ocupacao_s=dur_occ_par)
    pedido.liberado.succeed()
    for lado, no in ((s1, p1.no_origem), (s2, p2.no_origem), (s2, dest[p1.comboio.id]), (s1, dest[p2.comboio.id])):
        est.liberar_espera(lado, no)
    pu.comboio.posicao_no, pd.comboio.posicao_no = dest[pu.comboio.id], dest[pd.comboio.id]
    # Acorda o processo do `seguidor` que estava esperando em `yield par.concluido`.
    par.concluido.succeed()


# ------------------------------------------------------------------------------------------ eclusa (etapa 5)
def operar_eclusa(env: simpy.Environment, comboio: Comboio, seg: Segmento, ctx: Contexto,
                  carregado: Optional[bool] = None):
    """Processo de passagem completa de um comboio por uma eclusa (inteiro, desmembrado solo ou pareado).

    Fluxo resumido:
    1. Verifica se precisa desmembrar (`not seg.limites.admite(dim)`). Se sim e `coordenacao_ativa`, tenta
       `pareamento_previo` (se virar `seguidor`, espera `par.concluido` e sai).
    2. Coloca um `Pedido` na fila da eclusa (`ecl.solicitar(pedido)`). Só vai ao ponto de espera quem vai
       desmembrar ou encontra a eclusa ocupada/com fila.
    3. Aguarda `yield pedido.autorizado` (se virar `lider`, espera `par.seguidor_pronto` e roda `executar_par`).
    4. Executa as passagens:
       - Passagem inteira (`k = 1`): aproxima -> aguarda eventual reposicionamento -> ciclo da câmara ->
         cruza câmara -> sai e libera a eclusa via `marco_m` ao passar pelo ponto de espera de saída.
       - Desmembramento (`k >= 2`): deixa `k - 1` grupos na espera -> laço de `2k - 1` passagens alternando
         levar grupos e retornar escoteiro -> reagrupa no lado oposto -> libera a eclusa e sai.
    """
    t_seg_ini = env.now
    g = ctx.grafo
    ecl = ctx.eclusa(seg.estrutura_id)
    geo = ecl.geo
    entrada, saida = seg.nos[0], seg.nos[-1]
    lado = lado_do_no(g, entrada)
    outro = oposto(lado)
    dim = comboio.dimensoes(carregado)
    desmembra = not seg.limites.admite(dim)
    plano = planejar_desmembramento(comboio, seg.limites, seg.sentido, carregado, seg.estrutura_id) if desmembra else None
    passagens = plano.passagens if plano else [None]
    k = plano.n_grupos() if plano else 1
    extra = dict(estrutura_id=seg.estrutura_id)

    # 1. Tentativa de coordenação por empresa (apenas quando desmembra e coordenação ligada).
    modo, par, no_s, esp_parc_s = "solo", None, None, 0.0
    if desmembra and ctx.params.coordenacao_ativa:            # coordenação por empresa (etapa 8)
        modo, par, no_s, esp_parc_s = yield from pareamento_previo(env, comboio, seg, ctx, carregado, ecl, lado, entrada, plano)
        if modo == "seguidor":                                 # quem executa é o líder; depois segue para a saída
            t_pronto = env.now
            yield par.concluido
            fila_seg_s = max(0.0, par.t_inicio_execucao - t_pronto)
            yield from percorrer_arcos(env, comboio, geo.caminho(comboio.posicao_no, saida), ctx, carregado,
                                       fase="saida", **extra)
            dur_tot = env.now - t_seg_ini
            _registrar_fim_segmento(ctx, env, comboio, seg.estrutura_id, "eclusa", dur_tot, fila_s=fila_seg_s,
                                    transposicao_s=max(0.0, dur_tot - fila_seg_s), camara_s=par.tempo_camara_s,
                                    desmembrou=True)
            return

    # 2. Entrada na fila e ida opcional ao ponto de espera.
    # `ecl.solicitar(pedido)` ocorre na chegada a `entrada` para preservar a ordem de chegada na fila e
    # permitir reposicionamento em paralelo; porém, se a autorização disparar enquanto o comboio ainda
    # navega até `no_s`, ele pula `amarrar_na_fila` e segue direto (correção B4).
    vai_esperar = desmembra or not ecl.livre()
    dur_est = tempo_estrutural_segmento_s(ctx, comboio, seg, carregado)
    pedido = Pedido(comboio, lado, env.now, env.event(), env.event(), rotulo=comboio.id,
                    detalhes=dict(id_regra_npcf=seg.limites.id_regra,
                                  base_normativa="; ".join(seg.limites.bases_normativas)),
                    carregado=carregado, sentido=seg.sentido, par=(modo == "lider"),
                    duracao_estimada_s=dur_est)
    ecl.solicitar(pedido)
    if no_s is None and vai_esperar:
        no_s = ecl.reservar_espera(lado)
        ctx.log.registrar(env.now, comboio, "chegada_espera", seg.estrutura_id, no=no_s, lado=lado,
                          motivo="desmembrar" if desmembra else "eclusa_ocupada")
        yield from percorrer_arcos(env, comboio, geo.caminho(entrada, no_s), ctx, carregado, fase="ate_espera", **extra)
        t_cheg_pe = env.now
        if not desmembra and not pedido.autorizado.triggered:   # só amarra na fila se ainda não foi autorizado (B4)
            yield from amarrar(env, comboio, ctx, seg.estrutura_id, 1, "amarrar_na_fila", no_s)
    else:
        t_cheg_pe = env.now

    # 3. Aguarda autorização exclusiva da eclusa (com promoção secundário -> principal se aplicável).
    no_s = yield from _aguardar_autorizacao_com_promocao(
        env, comboio, ctx, ecl, pedido, no_s, carregado, amarrar_ao_promover=(not desmembra), lado=lado, **extra
    )
    fila_s = max(0.0, env.now - t_cheg_pe)
    if modo == "lider":
        par.lider.no_origem = no_s
        t_antes_pronto = env.now
        yield par.seguidor_pronto
        esp_pronto = max(0.0, env.now - t_antes_pronto)
        if esp_pronto > 0.0:
            ctx.log.registrar(env.now, comboio, "fim_espera_parceiro", seg.estrutura_id, desfecho="pareado",
                              espera_efetiva_s=esp_pronto, espera_desde_intencao_s=esp_pronto,
                              motivo="seguidor_pronto", viagem_id=comboio.viagem_id)
        esp_parc_s += esp_pronto
        yield from executar_par(env, par, ctx, "eclusa", pedido)
        yield from percorrer_arcos(env, comboio, geo.caminho(comboio.posicao_no, saida), ctx, carregado,
                                   fase="saida", **extra)
        dur_tot = env.now - t_seg_ini
        _registrar_fim_segmento(ctx, env, comboio, seg.estrutura_id, "eclusa", dur_tot, fila_s=fila_s,
                                espera_parceiro_s=esp_parc_s,
                                transposicao_s=max(0.0, dur_tot - fila_s - esp_parc_s),
                                camara_s=par.tempo_camara_s, desmembrou=True)
        return

    # 4. Início da operação solo: reposicionamento já pode estar rodando em paralelo (`pedido.repos`).
    repos = pedido.repos
    posicao = no_s or entrada
    if not desmembra and no_s:
        ecl.liberar_espera(lado, no_s)       # saiu do ponto de espera rumo à câmara
        no_s = None

    ctx.log.registrar(env.now, comboio, "desmembra" if desmembra else "passagem_inteira", seg.estrutura_id,
                      grupos=k, passagens=len(passagens))
    if desmembra:
        yield from amarrar(env, comboio, ctx, seg.estrutura_id, k - 1, "deixar_grupos_no_ponto_de_espera", posicao)

    no_o: Optional[str] = None
    carregando = 0
    tempo_camara_acum = 0.0
    for i, p in enumerate(passagens, start=1):
        retorno = p is not None and not p.chatas
        de, para = (outro, lado) if retorno else (lado, outro)
        car = False if retorno else carregado
        rotulo = f"{comboio.id}/p{i}"
        extra_p = dict(estrutura_id=seg.estrutura_id, passagem=i, retorno_vazio=retorno)

        # (a) Aproximação até o nó de câmara do lado `de`
        yield from percorrer_arcos(env, comboio, geo.caminho(posicao, geo.cam[de]), ctx, car, fase="aproximacao", **extra_p)
        t_cam0 = env.now
        if repos is not None:
            yield repos                                   # espera o reposicionamento, se ainda não terminou
            repos = None
        if ecl.nivel != de:                               # segurança: nunca eclusar com a câmara no nível errado
            yield env.process(ecl.reposicionar(de, comboio))
        # (b) Ciclo de eclusagem (enchimento/esvaziamento + portões + amarrações)
        ctx.log.registrar(env.now, comboio, "inicio_eclusagem", seg.estrutura_id, rotulo=rotulo, de=de, para=para,
                          id_regra_npcf=seg.limites.id_regra, base_normativa="; ".join(seg.limites.bases_normativas),
                          retorno_vazio=retorno)
        dur_ciclo = ecl.sortear_ciclo_s()
        if i >= 2 and ctx.params.eclusa_pipeline_escada_dupla and ecl.geo.n_camaras == 2:
            dur_ciclo *= 0.5
        yield env.timeout(dur_ciclo)
        ecl.nivel = para
        ecl.ciclos += 1
        ctx.log.registrar(env.now, comboio, "fim_eclusagem", seg.estrutura_id, rotulo=rotulo, duracao_s=dur_ciclo,
                          nivel=para, retorno_vazio=retorno)
        # (c) Travessia interna da(s) câmara(s) (em eclusa de 1 câmara, `cam[de] == cam[para]`, custo 0)
        yield from percorrer_arcos(env, comboio, geo.caminho(geo.cam[de], geo.cam[para]), ctx, car, fase="camara", **extra_p)
        tempo_camara_acum += env.now - t_cam0

        # (d) Caso passagem inteira: navega até `saida` e libera a eclusa ao cruzar a distância do ponto de espera.
        if not desmembra:                                 # sai direto; libera a eclusa ao passar pelo ponto de espera
            def liberar():
                dur_occ = max(0.0, env.now - pedido.t_autorizado)
                ctx.log.registrar(env.now, comboio, "liberou_eclusa", seg.estrutura_id, desmembrou=False,
                                  coordenado=False, duracao_ocupacao_s=dur_occ, tempo_camara_s=tempo_camara_acum,
                                  tempo_deslocamento_pe_s=max(0.0, dur_occ - tempo_camara_acum))
                pedido.liberado.succeed()
            yield from percorrer_arcos(env, comboio, geo.caminho(geo.cam[para], saida), ctx, car, marco_m=geo.d_esp[para],
                                       ao_marco=liberar, fase="saida", **extra_p)
            dur_tot = env.now - t_seg_ini
            _registrar_fim_segmento(ctx, env, comboio, seg.estrutura_id, "eclusa", dur_tot, fila_s=fila_s,
                                    espera_parceiro_s=esp_parc_s,
                                    transposicao_s=max(0.0, dur_tot - fila_s - esp_parc_s),
                                    camara_s=tempo_camara_acum, desmembrou=False)
            return

        # (e) Caso desmembramento: leva o grupo ao ponto de espera do lado `para` ou volta a `no_s` buscar o próximo.
        # Reserva `no_o` uma única vez (na 1ª passagem carregada) para que todos os `k` grupos sejam deixados e
        # reagrupados no mesmo ponto de espera (corrige B2 para k >= 3).
        if retorno:
            destino = no_s                                # onde ficou o grupo seguinte
        else:
            if no_o is None:
                no_o = ecl.reservar_espera(para)          # reserva o nó onde os grupos serão reagrupados
            destino = no_o
        yield from percorrer_arcos(env, comboio, geo.caminho(geo.cam[para], destino), ctx, car, fase="ate_espera", **extra_p)
        posicao = destino
        if retorno:
            yield from amarrar(env, comboio, ctx, seg.estrutura_id, 1, "pegar_proximo_grupo", destino)
            if i == len(passagens) - 1:                   # pegou o último grupo: o ponto de espera deste lado fica livre
                ecl.liberar_espera(lado, no_s)
        else:
            carregando += 1
            if carregando < k:
                yield from amarrar(env, comboio, ctx, seg.estrutura_id, 1, "deixar_grupo_no_ponto_de_espera", destino)
            else:
                yield from amarrar(env, comboio, ctx, seg.estrutura_id, k - 1, "reagrupar_comboio", destino)

    # 5. Fim do desmembramento: libera a eclusa, libera o ponto de espera de saída e segue até o nó `saida`.
    ctx.log.registrar(env.now, comboio, "reagrupa", seg.estrutura_id)
    dur_occ = max(0.0, env.now - pedido.t_autorizado)
    ctx.log.registrar(env.now, comboio, "liberou_eclusa", seg.estrutura_id, desmembrou=True, coordenado=False,
                      duracao_ocupacao_s=dur_occ, tempo_camara_s=tempo_camara_acum,
                      tempo_deslocamento_pe_s=max(0.0, dur_occ - tempo_camara_acum))
    pedido.liberado.succeed()
    ecl.liberar_espera(outro, posicao)
    yield from percorrer_arcos(env, comboio, geo.caminho(posicao, saida), ctx, carregado, fase="saida", **extra)
    dur_tot = env.now - t_seg_ini
    _registrar_fim_segmento(ctx, env, comboio, seg.estrutura_id, "eclusa", dur_tot, fila_s=fila_s,
                            espera_parceiro_s=esp_parc_s,
                            transposicao_s=max(0.0, dur_tot - fila_s - esp_parc_s),
                            camara_s=tempo_camara_acum, desmembrou=True)


# ------------------------------------------------------------------------------------------ ponte e canal (etapa 6)
def operar_travessia(env: simpy.Environment, comboio: Comboio, seg: Segmento, ctx: Contexto,
                     carregado: Optional[bool] = None):
    """Passagem exclusiva por ponte ou canal: segue a mesma lógica de fila, espera, coordenação e
    desmembramento de `operar_eclusa`, mas sem ciclo de câmara nem reposicionamento.

    O tempo dentro da estrutura é puramente o deslocamento pelos arcos na velocidade normativa do gpkg
    (ex.: 3,88 nós em pontes, 4 nós em áreas de segurança) + amarrações de 2 min quando há espera/desmembramento.
    """
    t_seg_ini = env.now
    tipo_seg = seg.tipo.value
    g = ctx.grafo
    est = ctx.travessia(seg.estrutura_id)
    geo = est.geo
    entrada, saida = seg.nos[0], seg.nos[-1]
    lado = lado_do_no(g, entrada)
    outro = oposto(lado)
    desmembra = not seg.limites.admite(comboio.dimensoes(carregado))
    plano = planejar_desmembramento(comboio, seg.limites, seg.sentido, carregado, seg.estrutura_id) if desmembra else None
    passagens = plano.passagens if plano else [None]
    k = plano.n_grupos() if plano else 1
    extra = dict(estrutura_id=seg.estrutura_id)

    modo, par, no_s, esp_parc_s = "solo", None, None, 0.0
    if desmembra and ctx.params.coordenacao_ativa:            # coordenação por empresa (etapa 8)
        modo, par, no_s, esp_parc_s = yield from pareamento_previo(env, comboio, seg, ctx, carregado, est, lado, entrada, plano)
        if modo == "seguidor":
            t_pronto = env.now
            yield par.concluido
            fila_seg_s = max(0.0, par.t_inicio_execucao - t_pronto)
            yield from percorrer_arcos(env, comboio, geo.caminho(comboio.posicao_no, saida), ctx, carregado,
                                       fase="saida", **extra)
            dur_tot = env.now - t_seg_ini
            _registrar_fim_segmento(ctx, env, comboio, seg.estrutura_id, tipo_seg, dur_tot, fila_s=fila_seg_s,
                                    transposicao_s=max(0.0, dur_tot - fila_seg_s), desmembrou=True)
            return
    vai_esperar = desmembra or not est.livre()
    dur_est = tempo_estrutural_segmento_s(ctx, comboio, seg, carregado)
    pedido = Pedido(comboio, lado, env.now, env.event(), env.event(), rotulo=comboio.id,
                    detalhes=dict(id_regra_npcf=seg.limites.id_regra,
                                  base_normativa="; ".join(seg.limites.bases_normativas)),
                    carregado=carregado, sentido=seg.sentido, par=(modo == "lider"),
                    duracao_estimada_s=dur_est)
    est.solicitar(pedido)
    if no_s is None and vai_esperar:
        no_s = est.reservar_espera(lado)
        ctx.log.registrar(env.now, comboio, "chegada_espera", seg.estrutura_id, no=no_s, lado=lado,
                          motivo="desmembrar" if desmembra else "travessia_ocupada")
        yield from percorrer_arcos(env, comboio, geo.caminho(entrada, no_s), ctx, carregado, fase="ate_espera", **extra)
        t_cheg_pe = env.now
        if not desmembra and not pedido.autorizado.triggered:   # só amarra na fila se ainda não foi autorizado (B4)
            yield from amarrar(env, comboio, ctx, seg.estrutura_id, 1, "amarrar_na_fila", no_s)
    else:
        t_cheg_pe = env.now
    no_s = yield from _aguardar_autorizacao_com_promocao(
        env, comboio, ctx, est, pedido, no_s, carregado, amarrar_ao_promover=(not desmembra), lado=lado, **extra
    )
    fila_s = max(0.0, env.now - t_cheg_pe)
    if modo == "lider":
        par.lider.no_origem = no_s
        t_antes_pronto = env.now
        yield par.seguidor_pronto
        esp_pronto = max(0.0, env.now - t_antes_pronto)
        if esp_pronto > 0.0:
            ctx.log.registrar(env.now, comboio, "fim_espera_parceiro", seg.estrutura_id, desfecho="pareado",
                              espera_efetiva_s=esp_pronto, espera_desde_intencao_s=esp_pronto,
                              motivo="seguidor_pronto", viagem_id=comboio.viagem_id)
        esp_parc_s += esp_pronto
        yield from executar_par(env, par, ctx, "travessia", pedido)
        yield from percorrer_arcos(env, comboio, geo.caminho(comboio.posicao_no, saida), ctx, carregado,
                                   fase="saida", **extra)
        dur_tot = env.now - t_seg_ini
        _registrar_fim_segmento(ctx, env, comboio, seg.estrutura_id, tipo_seg, dur_tot, fila_s=fila_s,
                                espera_parceiro_s=esp_parc_s,
                                transposicao_s=max(0.0, dur_tot - fila_s - esp_parc_s), desmembrou=True)
        return

    posicao = no_s or entrada
    if not desmembra and no_s:
        est.liberar_espera(lado, no_s)
        no_s = None
    ctx.log.registrar(env.now, comboio, "desmembra" if desmembra else "passagem_inteira", seg.estrutura_id,
                      grupos=k, passagens=len(passagens))
    if desmembra:
        yield from amarrar(env, comboio, ctx, seg.estrutura_id, k - 1, "deixar_grupos_no_ponto_de_espera", posicao)

    no_o: Optional[str] = None
    carregando = 0
    for i, p in enumerate(passagens, start=1):
        retorno = p is not None and not p.chatas
        de, para = (outro, lado) if retorno else (lado, outro)
        car = False if retorno else carregado
        extra_p = dict(estrutura_id=seg.estrutura_id, passagem=i, retorno_vazio=retorno)
        ctx.log.registrar(env.now, comboio, "inicio_travessia", seg.estrutura_id, passagem=i, de=de, para=para,
                          retorno_vazio=retorno, id_regra_npcf=seg.limites.id_regra)

        if not desmembra:                                     # sai direto; libera ao passar pelo ponto de espera de saída
            principal_saida = geo.esperas[para][0]
            def liberar():
                ctx.log.registrar(env.now, comboio, "liberou_travessia", seg.estrutura_id, desmembrou=False,
                                  coordenado=False, duracao_ocupacao_s=max(0.0, env.now - pedido.t_autorizado))
                pedido.liberado.succeed()
            yield from percorrer_arcos(env, comboio, geo.caminho(posicao, saida), ctx, car,
                                       marco_m=geo.distancia(posicao, principal_saida), ao_marco=liberar,
                                       fase="travessia", **extra_p)
            ctx.log.registrar(env.now, comboio, "fim_travessia", seg.estrutura_id, passagem=i)
            dur_tot = env.now - t_seg_ini
            _registrar_fim_segmento(ctx, env, comboio, seg.estrutura_id, tipo_seg, dur_tot, fila_s=fila_s,
                                    espera_parceiro_s=esp_parc_s,
                                    transposicao_s=max(0.0, dur_tot - fila_s - esp_parc_s), desmembrou=False)
            return

        if retorno:
            destino = no_s
        else:
            if no_o is None:
                no_o = est.reservar_espera(para)
            destino = no_o
        yield from percorrer_arcos(env, comboio, geo.caminho(posicao, destino), ctx, car, fase="travessia", **extra_p)
        ctx.log.registrar(env.now, comboio, "fim_travessia", seg.estrutura_id, passagem=i)
        posicao = destino
        if retorno:
            yield from amarrar(env, comboio, ctx, seg.estrutura_id, 1, "pegar_proximo_grupo", destino)
            if i == len(passagens) - 1:
                est.liberar_espera(lado, no_s)
        else:
            carregando += 1
            if carregando < k:
                yield from amarrar(env, comboio, ctx, seg.estrutura_id, 1, "deixar_grupo_no_ponto_de_espera", destino)
            else:
                yield from amarrar(env, comboio, ctx, seg.estrutura_id, k - 1, "reagrupar_comboio", destino)

    ctx.log.registrar(env.now, comboio, "reagrupa", seg.estrutura_id)
    ctx.log.registrar(env.now, comboio, "liberou_travessia", seg.estrutura_id, desmembrou=True, coordenado=False,
                      duracao_ocupacao_s=max(0.0, env.now - pedido.t_autorizado))
    pedido.liberado.succeed()
    est.liberar_espera(outro, posicao)
    yield from percorrer_arcos(env, comboio, geo.caminho(posicao, saida), ctx, carregado, fase="saida", **extra)
    dur_tot = env.now - t_seg_ini
    _registrar_fim_segmento(ctx, env, comboio, seg.estrutura_id, tipo_seg, dur_tot, fila_s=fila_s,
                            espera_parceiro_s=esp_parc_s,
                            transposicao_s=max(0.0, dur_tot - fila_s - esp_parc_s), desmembrou=True)


# ------------------------------------------------------------------------------------------ terminais (etapa 9)
def operar_terminal(env: simpy.Environment, comboio: Comboio, seg: Segmento, ctx: Contexto,
                    carregado: Optional[bool] = None, *, operacao: Optional[str] = None,
                    produto: Optional[str] = None, destino: Optional[str] = None,
                    sair_para: Optional[str] = None, tonelagem_alvo_t: Optional[float] = None):
    """Operação completa em um terminal (etapa 9): `carregamento`, `descarregamento`, `saida` ou `chegada`.

    Decisão automática de `operacao` quando não especificada:
    - Partindo do terminal (`seg.nos[0] == geo.terminal`): `'carregamento'` se a viagem é carregada, senão `'saida'` (volta vazia);
    - Chegando ao terminal: `'descarregamento'` se chegou carregado, senão `'chegada'` (fim da volta vazia).

    Fluxo de carregamento / descarregamento:
    1. Chega por `Entrada` e vai ao ponto de espera (na origem já começa posicionado no ponto de espera).
    2. Solicita um berço (`Carregamento`); se todos os berços estiverem ocupados, amarra na fila e aguarda.
       O comboio retém o berço alocado até concluir TODAS as suas barcaças e amarrar o comboio em `Saida`.
    3. Laço barcaça a barcaça: busca na espera (a partir da 2ª) -> desamarra (2 min) -> leva ao berço ->
       destampa (5 min) -> carrega/descarrega (`capacidade_t / vazao_t_h`) atualizando `chata.carga_t` e
       `comboio.tonelagem_t` ao vivo -> tampa (5 min) -> leva ao ponto `Saida` e deixa lá.
    4. Após a última barcaça, amarra o comboio em `Saida` (2 min), atualiza `comboio.carregado` e
       `comboio.produto`, libera o berço (`pedido.liberado.succeed()`) e navega para o rio (`sair_para`).
    """
    t_seg_ini = env.now
    term = ctx.terminal(seg.estrutura_id)
    geo = term.geo
    car_efetivo = comboio.carregado if carregado is None else carregado
    partindo = seg.nos[0] == geo.terminal
    if operacao is None:
        if partindo:
            operacao = "carregamento" if car_efetivo else "saida"
        else:
            operacao = "descarregamento" if car_efetivo else "chegada"
    if sair_para is None and partindo:
        sair_para = seg.nos[-1]
    extra = dict(estrutura_id=term.id)

    # Modo 1 — Saída simples (ex.: início da volta vazia logo após descarregar no destino)
    if operacao == "saida":
        comboio.posicao_no = geo.saida
        ctx.log.registrar(env.now, comboio, "saida_terminal", term.id, operacao="saida",
                          tonelagem_t=comboio.tonelagem_t, carregado=comboio.carregado,
                          viagem_id=comboio.viagem_id, destino=comboio.destino)
        if sair_para and sair_para != geo.saida:
            yield from percorrer_arcos(env, comboio, geo.caminho(geo.saida, sair_para), ctx, carregado=False,
                                       fase="saida", **extra)
        dur_tot = env.now - t_seg_ini
        _registrar_fim_segmento(ctx, env, comboio, term.id, "terminal", dur_tot,
                                operacao_terminal_s=dur_tot, operacao_terminal="saida")
        return

    # Modo 2 — Chegada vazia (ex.: fim da volta vazia ao terminal de origem, pronto para o próximo carregamento)
    if operacao == "chegada":
        no_esp = term.reservar_espera()
        if seg.nos[0] != geo.entrada:
            yield from percorrer_arcos(env, comboio, geo.caminho(seg.nos[0], geo.entrada), ctx, carregado=False,
                                       fase="entrada", **extra)
        yield from percorrer_arcos(env, comboio, geo.caminho(geo.entrada, no_esp), ctx, carregado=False,
                                   fase="ate_espera", **extra)
        ctx.log.registrar(env.now, comboio, "chegada_terminal", term.id, operacao="chegada", no=no_esp,
                          tonelagem_t=comboio.tonelagem_t, carregado=comboio.carregado,
                          viagem_id=comboio.viagem_id)
        term.liberar_espera(no_esp)
        dur_tot = env.now - t_seg_ini
        _registrar_fim_segmento(ctx, env, comboio, term.id, "terminal", dur_tot,
                                operacao_terminal_s=dur_tot, operacao_terminal="chegada")
        return

    # Modo 3/4 — Carregamento ou descarregamento completo
    no_esp = term.reservar_espera()
    if partindo:
        comboio.posicao_no = no_esp
        if operacao == "carregamento":
            # Garante que todas as chatas começam vazias (0 t) antes de iniciar o carregamento.
            comboio.esvaziar()
    else:
        car_chegada = (operacao == "descarregamento")
        if seg.nos[0] != geo.entrada:
            yield from percorrer_arcos(env, comboio, geo.caminho(seg.nos[0], geo.entrada), ctx, carregado=car_chegada,
                                       fase="entrada", **extra)
        yield from percorrer_arcos(env, comboio, geo.caminho(geo.entrada, no_esp), ctx, carregado=car_chegada,
                                   fase="ate_espera", **extra)

    ctx.log.registrar(env.now, comboio, "chegada_espera", term.id, no=no_esp, motivo=operacao,
                      tonelagem_t=comboio.tonelagem_t, carregado=comboio.carregado, viagem_id=comboio.viagem_id)
    t_cheg_pe = env.now

    # Solicita um berço; se todos estiverem ocupados, amarra na fila no ponto de espera.
    ocupado = not term.livre()
    pedido = PedidoTerminal(comboio, operacao, env.now, env.event(), env.event(),
                            detalhes=dict(id_regra_npcf=seg.limites.id_regra,
                                          base_normativa="; ".join(seg.limites.bases_normativas),
                                          viagem_id=comboio.viagem_id),
                            no_espera=no_esp)
    term.solicitar(pedido)
    if ocupado and not pedido.autorizado.triggered:
        yield from amarrar(env, comboio, ctx, term.id, 1, "amarrar_na_fila", no_esp)

    # Bloqueia até um berço ficar livre (com promoção secundário -> principal se aplicável).
    car_espera = (operacao == "descarregamento") if not partindo else False
    no_esp = yield from _aguardar_autorizacao_com_promocao(
        env, comboio, ctx, term, pedido, no_esp, car_espera, amarrar_ao_promover=True, **extra
    )
    fila_s = max(0.0, env.now - t_cheg_pe)
    berco = pedido.autorizado.value

    prod = produto if produto is not None else comboio.produto
    dest = destino if destino is not None else comboio.destino
    chatas = comboio.chatas()
    p = ctx.params
    ctx.log.registrar(env.now, comboio, "inicio_operacao_terminal", term.id, berco=berco, operacao=operacao,
                      n_barcacas=len(chatas), tonelagem_inicial_t=comboio.tonelagem_t,
                      produto=prod, viagem_id=comboio.viagem_id, origem=comboio.origem, destino=dest)

    # Ciclo individual para cada barcaça do comboio.
    cargas_alvo = (distribuir_carga(chatas, tonelagem_alvo_t)
                   if operacao == "carregamento" and tonelagem_alvo_t is not None else None)
    posicao = no_esp
    ton_total = 0.0
    for i, chata in enumerate(chatas, start=1):
        extra_b = dict(estrutura_id=term.id, barcaca=chata.id, indice_barcaca=i, berco=berco)
        # (a) Busca a próxima barcaça no ponto de espera (empurrador retorna escoteiro a partir da 2ª)
        if posicao != no_esp:
            yield from percorrer_arcos(env, comboio, geo.caminho(posicao, no_esp), ctx, carregado=False,
                                       fase="ate_espera", **extra_b)
        # (b) Desamarra 1 barcaça (2 min)
        dur_des = ctx.t(p.terminal_desamarrar_s, "terminal_desamarrar")
        ctx.log.registrar(env.now, comboio, "desamarrar_barcaca", term.id, barcaca=chata.id, no=no_esp,
                          duracao_s=dur_des)
        yield env.timeout(dur_des)
        if i == len(chatas):
            # Ao desamarrar a última barcaça, o ponto de espera fica livre para o próximo comboio.
            term.liberar_espera(no_esp)
        # (c) Leva a barcaça ao berço (`Carregamento`)
        car_ida = (operacao == "descarregamento")
        yield from percorrer_arcos(env, comboio, geo.caminho(no_esp, berco), ctx, carregado=car_ida,
                                   fase="ate_berco", **extra_b)
        # (d) Destampa (5 min)
        dur_dest = ctx.t(p.terminal_destampar_s, "terminal_destampar")
        ctx.log.registrar(env.now, comboio, "destampar_barcaca", term.id, barcaca=chata.id, berco=berco,
                          duracao_s=dur_dest)
        yield env.timeout(dur_dest)
        # (e) Carrega ou descarrega: atualiza a tonelagem da barcaça e calcula duração = ton / vazao_t_h
        if operacao == "carregamento":
            alvo_b = None if cargas_alvo is None else cargas_alvo[i - 1]
            ton = comboio.carregar_chata(chata, tonelagem_t=alvo_b, produto=prod, destino=dest)
        else:
            ton = comboio.descarregar_chata(chata)
        vazao_ef = (ctx.estocastico.amostrar_vazao_terminal_t_h(term.id, term.config.vazao_t_h, p, ctx.rng)
                    if ctx.estocastico is not None
                    else max(0.01, term.config.vazao_t_h * max(0.01, float(p.terminal_fator_vazao))))
        dur_op = ctx.t((ton / vazao_ef) * 3600.0, "terminal_operacao")
        ctx.log.registrar(env.now, comboio, "operacao_barcaca", term.id, operacao=operacao, barcaca=chata.id,
                          berco=berco, tonelagem_t=ton, tonelagem_comboio_t=comboio.tonelagem_t,
                          produto=chata.carga, vazao_t_h=vazao_ef, duracao_s=dur_op)
        yield env.timeout(dur_op)
        ton_total += ton
        # (f) Tampa (5 min)
        dur_tamp = ctx.t(p.terminal_tampar_s, "terminal_tampar")
        ctx.log.registrar(env.now, comboio, "tampar_barcaca", term.id, barcaca=chata.id, berco=berco,
                          duracao_s=dur_tamp)
        yield env.timeout(dur_tamp)
        # (g) Leva a barcaça ao ponto de saída (`Saida`) e a deixa lá
        car_saida = (operacao == "carregamento")
        yield from percorrer_arcos(env, comboio, geo.caminho(berco, geo.saida), ctx, carregado=car_saida,
                                   fase="ate_saida", **extra_b)
        posicao = geo.saida

    # Depois da última barcaça: amarra o comboio completo em `Saida` (2 min), atualiza o estado e libera o berço.
    dur_am = ctx.t(p.terminal_amarrar_comboio_s, "terminal_amarrar_comboio")
    ctx.log.registrar(env.now, comboio, "amarrar_comboio_terminal", term.id, no=geo.saida, duracao_s=dur_am)
    yield env.timeout(dur_am)

    if operacao == "carregamento":
        comboio.carregado = True
        comboio.produto = prod
    else:
        comboio.carregado = False
        comboio.produto = None
    term.operacoes_concluidas += 1
    term.tonelagem_movimentada_t += ton_total

    ctx.log.registrar(env.now, comboio, "fim_operacao_terminal", term.id, berco=berco, operacao=operacao,
                      tonelagem_movimentada_t=ton_total, tonelagem_comboio_t=comboio.tonelagem_t,
                      carregado=comboio.carregado, produto=comboio.produto, produto_movimentado=prod,
                      viagem_id=comboio.viagem_id, origem=comboio.origem, destino=comboio.destino)
    ctx.log.registrar(env.now, comboio, "liberou_terminal", term.id, berco=berco)
    pedido.liberado.succeed()

    # Se o comboio está partindo do terminal, percorre o arco final de saída até o nó de integração no rio.
    if sair_para and sair_para != geo.saida:
        yield from percorrer_arcos(env, comboio, geo.caminho(geo.saida, sair_para), ctx, carregado=comboio.carregado,
                                   fase="saida", **extra)
    dur_tot = env.now - t_seg_ini
    _registrar_fim_segmento(ctx, env, comboio, term.id, "terminal", dur_tot, fila_s=fila_s,
                            operacao_terminal_s=max(0.0, dur_tot - fila_s), operacao_terminal=operacao)


# ------------------------------------------------------------------------------------------ orquestração de rotas e viagens
def executar_rota(env: simpy.Environment, comboio: Comboio, rota: Rota, ctx: Contexto,
                  carregado: Optional[bool] = None, tonelagem_alvo_t: Optional[float] = None):
    """Executa todos os segmentos de uma `Rota` em ordem, registrando e encerrando o comboio no `Coordenador`.

    O bloco `try / finally` garante que, mesmo se ocorrer algum erro no meio da rota, o comboio é removido
    de `ctx.coord.viagens` (não fica como "fantasma" distorcendo previsões de ETA de outros comboios).
    """
    comboio.posicao_no = rota.nos[0]
    segs = rota.segmentos
    ctx.coord.registrar_viagem(comboio, rota, carregado)
    try:
        yield from _executar_segmentos(env, comboio, rota, ctx, carregado, tonelagem_alvo_t=tonelagem_alvo_t)
    finally:
        ctx.coord.encerrar(comboio.id)


def _executar_segmentos(env, comboio, rota, ctx, carregado, tonelagem_alvo_t: Optional[float] = None):
    """Despacha cada segmento da rota para o processo adequado conforme `seg.tipo`."""
    segs = rota.segmentos
    for idx, seg in enumerate(segs):
        # Informa ao Coordenador/previsao.py em qual segmento estamos e em que instante começamos.
        ctx.coord.atualizar(comboio.id, idx, env.now)
        cabe = seg.limites.admite(rota.dim)
        if seg.tipo is TipoSegmento.NAVEGACAO:
            if not cabe:
                raise NotImplementedError(f"desmembramento em navegação aberta ({seg.arcos[0]}...): não há ponto de espera no gpkg; a definir")
            if seg.zona_critica_id:
                yield from navegar_zona(env, comboio, seg, ctx, carregado)
                continue
            # Olha um segmento à frente: se o próximo é zona crítica, planeja a janela e calcula redução de velocidade.
            prox = segs[idx + 1] if idx + 1 < len(segs) else None
            fator = 1.0
            if prox is not None and prox.tipo is TipoSegmento.NAVEGACAO and prox.zona_critica_id:
                fator = planejar_zona(ctx, comboio, seg, prox, carregado)     # reduz a velocidade antes da zona
            yield from navegar(env, comboio, seg, ctx, carregado, fator)
        elif seg.tipo is TipoSegmento.ECLUSA:
            yield from operar_eclusa(env, comboio, seg, ctx, carregado)
        elif seg.tipo in (TipoSegmento.PONTE, TipoSegmento.CANAL):
            yield from operar_travessia(env, comboio, seg, ctx, carregado)
        else:
            yield from operar_terminal(env, comboio, seg, ctx, carregado, tonelagem_alvo_t=tonelagem_alvo_t)


def executar_viagem(env: simpy.Environment, comboio: Comboio, viagem, ctx: Contexto):
    """Executa uma `Viagem` completa da planilha: ida (carregamento -> trajeto -> descarregamento)
    e, quando `viagem.volta=True`, retorno vazio até o terminal de origem."""
    if viagem.partida_s > env.now:
        yield env.timeout(viagem.partida_s - env.now)
    comboio.definir_viagem(viagem_id=viagem.id, origem=viagem.origem, destino=viagem.destino, produto=viagem.produto)
    rota_ida = ctx.roteador.rota(viagem.origem, viagem.destino, comboio, carregado=viagem.carregado)
    ctx.log.registrar(env.now, comboio, "inicio_viagem", viagem.origem, viagem_id=viagem.id,
                      origem=viagem.origem, destino=viagem.destino, carregado=viagem.carregado,
                      volta=viagem.volta, produto=viagem.produto, extensao_rota_m=rota_ida.extensao_m)
    yield from executar_rota(env, comboio, rota_ida, ctx, carregado=viagem.carregado)
    if viagem.volta:
        comboio.definir_viagem(origem=viagem.destino, destino=viagem.origem, produto=None)
        rota_volta = ctx.roteador.rota(viagem.destino, viagem.origem, comboio, carregado=False)
        ctx.log.registrar(env.now, comboio, "inicio_volta", viagem.destino, viagem_id=viagem.id,
                          origem=viagem.destino, destino=viagem.origem, carregado=False,
                          extensao_rota_m=rota_volta.extensao_m)
        yield from executar_rota(env, comboio, rota_volta, ctx, carregado=False)
    comboio.viagens_concluidas += 1
    ctx.log.registrar(env.now, comboio, "fim_viagem", comboio.posicao_no or viagem.destino, viagem_id=viagem.id,
                      tonelagem_t=comboio.tonelagem_t, carregado=comboio.carregado,
                      viagens_concluidas=comboio.viagens_concluidas)


def rodar_cenario(grafo: Grafo, itens: list, params: Optional[Parametros] = None, coordenacao: Optional[bool] = None,
                  config_eclusas: Optional[dict[str, ConfigEclusa]] = None,
                  config_terminais: Optional[dict[str, ConfigTerminal]] = None,
                  amostrador: Optional[Callable[[float, str, random.Random], float]] = None,
                  estocastico: Optional[bool] = None,
                  perfil_estocastico: Optional[PerfilEstocastico] = None) -> Contexto:
    """Roda um cenário programático `(comboio, rota, atraso_s)` do início ao fim e devolve o `Contexto`.

    `coordenacao`: quando informado (`True`/`False`), sobrescreve `params.coordenacao_ativa` sobre uma cópia
    de `params` — ideal para rodar exatamente o mesmo cenário com e sem coordenação (comparação A/B).
    `estocastico`: quando informado (`True`/`False`), liga/desliga `perfil_estocastico`.
    """
    import copy
    params = copy.copy(params or Parametros())
    if coordenacao is not None:
        params.coordenacao_ativa = coordenacao
    if estocastico is not None:
        params.estocastico_ativo = estocastico
    est_eff = perfil_estocastico if params.estocastico_ativo else None
    ctx = criar_contexto(grafo, params, config_eclusas=config_eclusas, config_terminais=config_terminais,
                         amostrador=amostrador, estocastico=est_eff)
    for comboio, rota, atraso in itens:
        # Os parâmetros default `comboio=comboio, ...` congelam os valores desta iteração do `for`
        # (evitam o clássico bug de closure tardia em Python, onde todos pegariam o último item do loop).
        def lancar(comboio=comboio, rota=rota, atraso=atraso):
            yield ctx.env.timeout(atraso)
            yield from executar_rota(ctx.env, comboio, rota, ctx)
        ctx.env.process(lancar())
    ctx.env.run()
    return ctx


def rodar_entrada(grafo: Grafo, entrada, coordenacao: Optional[bool] = None,
                  amostrador: Optional[Callable[[float, str, random.Random], float]] = None,
                  until_s: Optional[float] = None, bissexto: bool = False,
                  estocastico: Optional[bool] = None,
                  partida_escalonada: Optional[bool] = None,
                  modo_despacho: Optional[str] = None) -> Contexto:
    """Roda a simulação definida em uma `Entrada` (lida da planilha `.xlsx`).

    - Se `entrada.demanda` tiver linhas preenchidas, roda no modo **Demanda mensal em fluxo contínuo**
      (`DespachanteDemanda` + `executar_ciclo_demanda` para cada comboio da frota em paralelo).
    - Caso contrário, roda no modo **Viagens** (agenda explícita: viagens do mesmo comboio em sequência,
      comboios distintos em paralelo).
    `estocastico`: quando informado (`True`/`False`), sobrescreve `estocastico_ativo` da planilha
    (ideal para voltar rapidamente ao modo determinístico de auditoria sem editar o `.xlsx`).
    `partida_escalonada`: quando informado (`True`/`False`), sobrescreve `partida_escalonada` da planilha.
    `until_s`: horizonte opcional em segundos (`ctx.env.run(until=until_s)`).
    """
    import copy
    params = copy.copy(entrada.parametros)
    if coordenacao is not None:
        params.coordenacao_ativa = coordenacao
    if estocastico is not None:
        params.estocastico_ativo = estocastico
    if partida_escalonada is not None:
        params.partida_escalonada = partida_escalonada
    if modo_despacho is not None:
        params.modo_despacho = modo_despacho
    perfil_est = getattr(entrada, "estocastico", None) if params.estocastico_ativo else None
    g = entrada.aplicar_no_grafo(grafo)
    ctx = criar_contexto(g, params, config_eclusas=entrada.eclusas, config_terminais=entrada.terminais,
                         amostrador=amostrador, estocastico=perfil_est)
    ctx.until_s = until_s
    if getattr(entrada, "demanda", None):
        from .demanda import DespachanteDemanda, calcular_atrasos_iniciais_s, executar_ciclo_demanda
        desp = DespachanteDemanda(ctx.env, entrada.demanda, bissexto=bissexto,
                                  modo_despacho=params.modo_despacho, semente=params.semente)
        ctx.despachante = desp
        atrasos = calcular_atrasos_iniciais_s(ctx, entrada.comboios, desp) if params.partida_escalonada else {}
        for comboio in entrada.comboios.values():
            atr = atrasos.get(comboio.id, 0.0)
            def lancar_dem(comboio=comboio, atr=atr):
                yield from executar_ciclo_demanda(ctx.env, comboio, desp, ctx, atraso_inicial_s=atr)
            ctx.env.process(lancar_dem())
    else:
        por_comboio: dict[str, list] = {}
        for v in sorted(entrada.viagens, key=lambda x: x.partida_s):
            por_comboio.setdefault(v.comboio_id, []).append(v)
        for cid, lista in por_comboio.items():
            comboio = entrada.comboios[cid]
            # Mesmo congelamento de variáveis por argumento default para cada processo de comboio.
            def lancar(comboio=comboio, lista=lista):
                for v in lista:
                    yield from executar_viagem(ctx.env, comboio, v, ctx)
            ctx.env.process(lancar())
    if until_s is not None:
        ctx.env.run(until=until_s)
    else:
        ctx.env.run()
    return ctx
