# Simulador HTP (Gêmeo Digital da Hidrovia Tietê-Paraná)

Instalação das dependências (uma vez):
```powershell
pip install geopandas networkx pytest simpy pandas openpyxl matplotlib scipy
```

Base geográfica (`dados/`):
`dados/Hidrovia_Tiete_Parana_preenchido_v11.gpkg` (com apenas os terminais LDC operantes em São Simão `EST74` e Pederneiras `EST17`).

## Cenário Base 2025 Oficial
- **Demanda:** `2.036.256 t` (fev–dez/2025, Soja + Milho, `Terminal LDC Sao Simao` $\leftrightarrow$ `Terminal LDC Pederneiras`, com suporte a *backhaul*).
- **Frota:** `17` comboios Duplo-Tietê `2x2` (`6` LDC + `8` TNPM_PBV + `3` EGTM, `101.760 t`).
- **Parâmetros padrão:** `modo_despacho = diario`, `partida_escalonada = nao`, `aquecimento_dias = 0`, `janela_coordenacao_min = 30`, `escopo_coordenacao = empresa`, velocidades sob pontes `2,91 nós` (carregado) e `3,88 nós` (vazio).

## Comandos principais (rodar dentro de `htp_projeto/`)

- **Suíte completa de testes automatizados:**
  - `pytest -q` (`221` testes cobrindo grafo, roteamento, eclusas/pipeline `b2`, pontes/canais, zonas críticas, coordenação, terminais, despacho diluído, *backhaul*, condições extremas `C11`, Welch `C9`, modo determinístico e Monte Carlo CRN).

- **Cenário Base 2025 (`exemplo_demanda_2025.py`):**
  - `python exemplo_demanda_2025.py` *(fevereiro/2025 rápido, comparação A/B determinística)*
  - `python exemplo_demanda_2025.py --ano-todo` *(fev–dez/2025 completo, pacotes padronizados XLSX + CSVs)*
  - `python exemplo_demanda_2025.py --ano-todo --replicacoes=10` *(Monte Carlo A/B com Números Aleatórios Comuns e IC 95%)*
  - `python exemplo_demanda_2025.py --escalonar` *(liga opcionalmente o escalonamento em `t=0`)*

- **Bateria experimental do TCC:**
  - **C9 (Diagnóstico de *warm-up* de Welch):** `python experimento_welch_warmup.py --replicacoes=10`
  - **C1 (Regimes de liberação da demanda):** `python experimento_despacho_c1.py --replicacoes=10`
  - **C5 Parte 2 (Pipeline `b2` em escada dupla e distância dos P.E.s):** `python experimento_eclusa_c5_p2.py --replicacoes=10`
  - **C4 (Frota mínima e sensibilidade à frota):** `python experimento_frota_c4.py --deterministico --frotas=5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20` *(ou sem `--deterministico` para Monte Carlo)*
  - **C6 (Sensibilidade global OAT $\pm 20\%$ — Tornado):** `python experimento_tornado_c6.py`
  - **C7 (Janela de coordenação $W$ e escopo):** `python experimento_coordenacao_c7.py`
  - **C3 (Demanda escalada `1,0×..3,0×` e *backhaul* `30%`):** `python experimento_expansao_c3.py`
  - **Sensibilidade da vazão nos terminais:** `python experimento_sensibilidade_vazao.py --pasta-saida=saidas/etapa_4_sensibilidade_vazao` *(aceita `--deterministico` e `--vazoes=...`)*

- **Utilitários de auditoria passo a passo:**
  - `python exemplo_passo_a_passo.py` *(resumo cronológico por comboio em fev/2025)*
  - `python exemplo_dois_comboios.py` *(cenário didático com 2 comboios LDC)*
  - `python exemplo_estocastico.py` *(comparação rápida `estocastico=False` vs `True` + 5 replicações)*

## Planilhas de entrada (`dados/`)
- `dados/entrada_simulacao.xlsx` (modelo base editável) e `dados/entrada_demanda_2025.xlsx` (cenário base 2025).
- **9 abas:** `Leia-me`, `Parametros`, `Terminais`, `Trechos_Omissos`, `Embarcacoes`, `Comboios`, `Rios`, `Viagens` e `Demanda`.
