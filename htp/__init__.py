"""Gêmeo digital da Hidrovia Tietê-Paraná (TCC, Tema 7): simulador a eventos discretos.

Este arquivo (`__init__.py`) define a "porta de entrada" (API pública) do pacote `htp/`.
Tudo o que é importado aqui pode ser acessado diretamente via `from htp import ...` sem
precisar saber em qual submódulo interno cada classe ou função está definida.
"""
from .carregador import ErroGrafo, Grafo, carregar_grafo
from .demanda import (DespachanteDemanda, ItemDemanda, calcular_atrasos_iniciais_s, executar_ciclo_demanda,
                      ler_demanda_hidrovia_xlsx, montar_linhas_demanda_por_tonelagem)
from .desmembramento import ImpossivelDesmembrar, Passagem, PlanoPassagens, planejar_desmembramento
from .entrada import (Entrada, ErroEntrada, Viagem, carregar_entrada, criar_planilha_modelo,
                      preencher_aba_demanda, preencher_distribuicoes_padrao)
from .eclusa import (ConfigEclusa, Eclusa, GeometriaEclusa, PoliticaDescendoPrimeiro, PoliticaEclusagem,
                     PoliticaFIFO, PoliticaMesmoNivel, PoliticaVazioDescendo, config_eclusas_padrao,
                     criar_politica_fila)
from .estocastico import (Distribuicao, PerfilEstocastico, aplicar_holm_bonferroni, comparar_ab_replicacoes,
                          exportar_replicacoes_xlsx, replicacoes_para_dataframes, resumo_estatistico,
                          rodar_replicacoes, t_pareado_pvalor)
from .frota import Chata, Comboio, Empurrador, distribuir_carga
from .frota_padrao import comboio_padrao
from .kpis import (calcular_kpis, comparar_ab, exportar_kpis_csv, exportar_kpis_xlsx,
                   exportar_pacote_padronizado, kpis_para_dataframes)
from .limites import LimitesArco
from .log import Evento, LogEventos
from .parametros import Parametros
from .rota import Rota, Segmento
from .roteador import Roteador, SemRota
from .simulacao import (Contexto, criar_contexto, executar_rota, executar_viagem, navegar, operar_eclusa,
                        operar_terminal, operar_travessia, rodar_cenario, rodar_entrada)
from .terminal import (ConfigTerminal, GeometriaTerminal, PedidoTerminal, PoliticaTerminalPorOperacao, Terminal,
                       config_terminais_padrao, criar_politica_terminal)
from .validacao import RelatorioValidacao, validar
from .velocidade import Velocidade, velocidade_efetiva

# `__all__` declara oficialmente os símbolos exportados em `from htp import *`.
__all__ = ["carregar_grafo", "Grafo", "ErroGrafo", "validar", "RelatorioValidacao", "Chata", "Empurrador",
           "Comboio", "LimitesArco", "Parametros", "Roteador", "SemRota", "Rota", "Segmento", "Evento",
           "LogEventos", "calcular_kpis", "comparar_ab", "kpis_para_dataframes", "exportar_kpis_xlsx",
           "exportar_kpis_csv", "exportar_pacote_padronizado", "Contexto", "criar_contexto", "executar_rota", "executar_viagem", "navegar",
           "Velocidade", "velocidade_efetiva", "comboio_padrao", "planejar_desmembramento", "PlanoPassagens",
           "Passagem", "ImpossivelDesmembrar", "Eclusa", "PoliticaEclusagem", "PoliticaFIFO", "PoliticaMesmoNivel",
           "PoliticaDescendoPrimeiro", "PoliticaVazioDescendo", "criar_politica_fila", "ConfigEclusa",
           "GeometriaEclusa", "config_eclusas_padrao", "ConfigTerminal", "GeometriaTerminal", "PedidoTerminal",
           "PoliticaTerminalPorOperacao", "criar_politica_terminal", "Terminal", "config_terminais_padrao",
           "operar_eclusa", "operar_travessia", "operar_terminal", "rodar_cenario", "rodar_entrada", "Entrada",
           "ErroEntrada", "Viagem", "carregar_entrada", "criar_planilha_modelo", "preencher_aba_demanda",
           "DespachanteDemanda", "ItemDemanda", "calcular_atrasos_iniciais_s", "executar_ciclo_demanda", "ler_demanda_hidrovia_xlsx",
           "montar_linhas_demanda_por_tonelagem", "distribuir_carga", "preencher_distribuicoes_padrao",
           "Distribuicao", "PerfilEstocastico", "resumo_estatistico", "t_pareado_pvalor", "aplicar_holm_bonferroni",
           "rodar_replicacoes", "comparar_ab_replicacoes", "replicacoes_para_dataframes", "exportar_replicacoes_xlsx"]
