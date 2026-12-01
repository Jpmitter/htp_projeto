# Simulador HTP (Gêmeo Digital da Hidrovia Tietê-Paraná)

Instalação das dependências (uma vez):
    pip install geopandas networkx pytest simpy pandas openpyxl matplotlib

Base geográfica (`dados/`):
    htp_projeto/dados/Hidrovia_Tiete_Parana_preenchido_v11.gpkg

## Comandos principais (rodar dentro de `htp_projeto/`)

- **Suíte completa de testes:**
  `pytest -q` (194 testes automatizados cobrindo roteamento, eclusas, pontes/canais, zonas críticas, coordenação, terminais, demanda contínua, partida escalonada, sensibilidade de vazão e modo estocástico)

- **Cenário base 2025 (operação nos terminais LDC com 17 comboios — 6 LDC + 11 contratados):**
  - `python exemplo_demanda_2025.py` *(fevereiro/2025, comparação A/B determinística)*
  - `python exemplo_demanda_2025.py --ano-todo` *(fev–dez/2025 completo, 2,04 Mt)*
  - `python exemplo_demanda_2025.py --estocastico` *(ativa distribuições triangulares da planilha)*
  - `python exemplo_demanda_2025.py --replicacoes=10` *(Monte Carlo com média e IC 95%)*
  - `python exemplo_demanda_2025.py --sem-escalonar` *(desliga o escalonamento inicial em t=0 para auditoria)*
  - `python exemplo_demanda_2025.py --aquecimento-dias=14` *(descarta o transiente inicial dos KPIs)*

- **Análise de sensibilidade da vazão nos terminais (TCC — 6 níveis `400..1500 t/h`, `SEM` vs. `COM` coordenação):**
  - `python experimento_sensibilidade_vazao.py` *(roda fev–dez/2025 em paralelo com `N=10` replicações Monte Carlo e gera `saidas/sensibilidade_vazao_2025.xlsx` + gráficos 300 dpi em `saidas/graficos_sensibilidade/`)*
  - `python experimento_sensibilidade_vazao.py --fev --replicacoes=2` *(amostra rápida de fevereiro)*

- **Comparação estocástica e auditoria determinística:**
  `python exemplo_estocastico.py` *(compara `estocastico=False` vs. `True` e exporta 5 replicações A/B para `saidas/estocastico_ab_replicacoes.xlsx`)*

- **Auditoria passo a passo (logs legíveis em `saidas/`):**
  - `python exemplo_passo_a_passo.py` *(17 comboios, fev/2025; aceita `--sem-coord` e `--comboios=LDC_A1,EGTM1`)*
  - `python exemplo_dois_comboios.py` *(cenário limpo com 2 comboios LDC)*

## Planilhas de entrada (`dados/`)
- `dados/entrada_simulacao.xlsx` (modelo base editável no Excel) e `dados/entrada_demanda_2025.xlsx` (cenário base 2025).
- **9 abas:** `Leia-me`, `Parametros` (inclui `estocastico_ativo` para ligar/desligar a estocasticidade, `partida_escalonada` para distribuir partidas iniciais na Demanda sem fila artificial em t=0, `aquecimento_dias`, políticas operacionais e distribuições `fixo | triangular | uniforme`), `Terminais`, `Trechos_Omissos`, `Embarcacoes`, `Comboios`, `Rios`, `Viagens` e `Demanda`.
- Os tempos de enchimento/esvaziamento das eclusas vêm diretamente da coluna `Ecl_Tempo_Enchimento_min` do `.gpkg` v11.
