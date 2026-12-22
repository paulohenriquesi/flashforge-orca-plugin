# Instruções para agentes (Claude e outros)

Plugin Python do OrcaSlicer para a FlashForge Creator 5 / 5 Pro. O dono do projeto é o PH (@ph3dmaker). Responda a ele em português do Brasil.

## Objetivo (nas palavras do PH)

1. Uma aba de dispositivo para a Creator 5 dentro do OrcaSlicer, "com as minhas opções de visualização e edição".
2. Ao enviar o projeto pelo OrcaSlicer, poder mapear filamentos: "o filamento da posição 8 no Orca Slicer é o da posição 4 na Creator 5".

## Estado em 22/12/2026

- `creator5/creator5.py` v0.1.0 está escrito. É o plugin inteiro: um arquivo, só biblioteca padrão.
- Testado **só fora do OrcaSlicer**: `tests/run_tests.py` (módulo `orca` simulado + impressora simulada) e a aba aberta num navegador com `tests/serve_page.py`.
- **Nunca foi carregado dentro do OrcaSlicer e nunca falou com a impressora real.** Tudo que este arquivo diz sobre o comportamento do Orca foi lido no código-fonte da versão 2.5.4, não executado.
- Foi copiado para a pasta de plugins do Orca no Windows do PH, sem ser aberto lá. A cópia do Windows não tem o ajuste de pasta temporária do macOS (`job_temp_grants`), que não muda nada no Windows.
- O PH vai testar a partir do Mac. O próximo trabalho é o roteiro da seção "Primeiro teste real".

## Regras de trabalho

- Não diga que algo funciona sem ter visto funcionar no OrcaSlicer ou na impressora. Separe sempre "testado na simulação" de "testado de verdade".
- O check code da impressora é uma credencial. O PH digita na aba do plugin; nunca peça no chat, nunca escreva em arquivo do repositório, commit ou log. O mesmo vale para IP e número de série reais: não vão para o repositório.
- `settings.json` (configuração salva pelo plugin) fica na pasta de dados do Orca e nunca entra no repositório.
- Mantenha o plugin em um arquivo só e sem dependências externas. O Orca carrega um `.py` por pasta de plugin.
- Rode `python3 tests/run_tests.py` antes de cada commit. Mudou comportamento? Mude ou acrescente o teste junto.
- Primeiro teste na impressora real: peça pequena e alguém por perto. Um mapeamento errado aquece e usa o bico errado.
- Não aprove avisos de permissão do OrcaSlicer no lugar do PH; ele responde.
- Mensagens ao usuário (aba, erros) em pt-BR. Texto que vai para o Orca em JSON segue o formato do Orca.

## Arquivos

```
creator5/creator5.py   o plugin (cliente HTTP, reescrita de G-code, aba, agente)
tests/run_tests.py     testes offline; define também a impressora simulada
tests/stub/orca.py     módulo `orca` falso, o mínimo que o plugin usa
tests/serve_page.py    serve a aba em http://127.0.0.1:8765/ ligada à impressora simulada
```

## Instalar no macOS para testar

A pasta de dados do OrcaSlicer no macOS é `~/Library/Application Support/OrcaSlicer` (confira que existe; não foi verificado neste projeto).

```sh
mkdir -p ~/Library/Application\ Support/OrcaSlicer/orca_plugins/creator5
cp creator5/creator5.py ~/Library/Application\ Support/OrcaSlicer/orca_plugins/creator5/creator5.py
```

Copie o arquivo (não use link simbólico: o Orca confere caminhos reais nas permissões). A pasta e o arquivo precisam ter o mesmo nome (`creator5`), porque a chave do plugin vem do nome do arquivo. Depois de cada mudança no código, copie de novo e reinicie o Orca.

Precisa de OrcaSlicer com sistema de plugins Python. O código foi escrito contra a **2.5.4**; confira a versão instalada no Mac antes de qualquer coisa. Em versão mais nova a API pode ter mudado (a `main` do Orca já era 2.6.0-dev em dezembro de 2026).

No Orca: diálogo de Plugins → habilitar "Creator 5" (ou "Install local plugin" apontando para o arquivo). Logs: `~/Library/Application Support/OrcaSlicer/log/`, incluindo `python_*.log`.

## Ligar o agente de impressão

1. No preset da impressora, IP dela como host (botão de conexão ao lado do nome da impressora). Sem host o Orca não seleciona a máquina.
2. Preferências → Desenvolvedor → Recursos experimentais → "Use printer agents instead of print hosts".
3. Configurações da impressora → Informações básicas → Avançado → Printer Agent → "FlashForge Creator 5 (plugin)".
4. Na aba Creator 5: IP, número de série, check code → "Salvar e conectar". Reiniciar o Orca depois, para ele pedir todas as permissões de uma vez no carregamento.

## Como o plugin funciona

- `Hub` (objeto único `HUB`): configuração, último `/detail`, thread de leitura (`creator5-poll`), fila de comandos. Aba e agente usam o mesmo `Hub`.
- `C5Client`: API local da impressora por `http.client`. `call()` para JSON, `upload()` para multipart em streaming.
- `C5Page` (`orca.pages`): aba "Creator 5". HTML e JS estão na constante `PAGE_HTML`. A página fala com o Python por `window.orca.postMessage` / `orca.onMessage`; o Python responde com `post_message`. Mensagens: `ready`, `ping`, `connect`, `set`, `cmd`, `files`, `thumb`, `print` → `state`, `toast`, `files`, `thumb`.
- `C5Agent` (`orca.printer_agent`, id `creator5_lan`): atende os botões Imprimir e Enviar do Orca.
- Envio (`Hub.send_job`): abre `Metadata/plate_<n>.gcode` de dentro do 3MF do trabalho → descobre as ferramentas usadas (`scan_tools`) → decide o slot de cada filamento (`resolve_mapping`) → reescreve o G-code (`rewrite_gcode`) num arquivo temporário na pasta do plugin → `/uploadGcode` com `printNow: false` → `/printGcode`.
- Reescrita: troca linhas `T<n>` e o parâmetro `T<n>` de `M104`/`M109`. Filamento 8 → slot 4 vira `T7` → `T3`. Não toca em comentários nem em `M106 P…` (ventoinhas do perfil, não são por ferramenta). `M104`/`M109` de ferramenta fora do mapa: fica como está se o bico existe (0 a 3), vira comentário se não existe.
- De onde vem o mapeamento: `params.ams_mapping` do diálogo de impressão (lista por filamento com a bandeja 0 a 3, ou -1) e a tabela da aba (`map_table`, `{"8": 4}`). `map_mode` `auto` = diálogo primeiro, tabela cobre o que faltar; `table` = tabela primeiro. Sem nenhum dos dois: filamento N → slot N se N ≤ 4 e o slot estiver livre; senão erro.
- `slot_mode`: `real` publica para o Orca o material de cada slot como a impressora informa; `free` publica as bandejas sem tipo, porque o seletor do Orca recusa bandeja de material diferente do filamento.

## Fatos do OrcaSlicer 2.5.4 (lidos no fonte, não executados)

Plugin e permissões:
- Pasta `orca_plugins/<nome>/` com um `.py` de entrada e bloco PEP 723 `[tool.orcaslicer.plugin]`. `@orca.plugin` numa subclasse de `orca.base`; `register_capabilities()` chama `orca.request_permissions(...)` e `orca.register_capability(Classe)`.
- `orca.request_permissions(network=["http://<host>"])` libera todas as portas daquele host, inclusive socket. Um aviso único no carregamento; negar aborta o carregamento.
- Use `http.client`, não `urllib`: com `urllib` a permissão fica presa à URL exata. `http.client` também preserva a caixa dos nomes de cabeçalho (`serialNumber`, `checkCode`).
- Aviso de permissão só é modal e vale na hora quando o evento acontece na thread da interface. Fora dela, a chamada é negada (`PermissionError`) e o "Sim" só vale na próxima tentativa. Por isso a primeira conexão (`Hub.connect`) roda dentro de `on_message`, que é thread da interface.
- A pasta de dados do Orca é livre para ler e gravar (menos nomes com "secret", "cert", "conf"). `orca.host.plugin.storage()` devolve a pasta do plugin lá dentro e só funciona chamada de dentro de um callback do plugin.
- O 3MF do trabalho fica em `<temp>/orcaslicer_model/...`, fora das pastas livres, e é lido numa thread de trabalho. Por isso a permissão `fs_read` dessa pasta é declarada no carregamento (`job_temp_grants`).
- Criar ou apagar arquivo fora da pasta de dados sempre pergunta e nunca fica salvo. Não use `tempfile.mkstemp`, `tempfile.gettempdir()` nem `os.mkdir` fora da pasta do plugin.
- `orca.host.app_language()` não existe na 2.5.4.

Agente de impressão:
- Todos os métodos centrais precisam existir (faltando → -1). 0 = sucesso, -7010 = não suportado, -18 = cancelado.
- Na seleção da máquina o Orca chama `connect_printer(params)`; o plugin responde com `local_connect(0, dev_id, "0")`. O Orca então manda `pushall` e `get_version` por `send_message_to_printer`.
- O diálogo de impressão só fica pronto depois de receber, pelo callback `local_message`, uma resposta `get_version` (com `module`) e um `push_status` no formato Bambu, com o bloco `ams` de 1 unidade e 4 bandejas. Ver `build_push` e `build_ams`.
- Antes de imprimir o Orca chama `start_send_gcode_to_sdcard` com `project_name == "verify_job"`; tem que devolver 0. Depois chama `start_local_print(params, update_fn, cancel_fn)`; `params.filename` é o 3MF da placa e `plate_index` começa em 1.
- `update_fn(estágio, código, texto)`: 0 criar, 1 upload (código = porcentagem, texto não vazio), 3 enviando, 6 terminado, 7 erro.

## API local da Creator 5 (não oficial)

- HTTP na porta 8898, POST JSON com `serialNumber` e `checkCode`. Resposta `code`: 0 ok, -1 parâmetro, -2 modo LAN desligado, 1 credencial errada, 2 ocupada, 3 arquivo não existe.
- `/detail`, `/control` (`payload: {cmd, args}`), `/gcodeList`, `/gcodeThumb`, `/printGcode`, `/uploadGcode` (multipart, campo `gcodeFile`, opções em cabeçalhos HTTP).
- `/control` responde sucesso até para comando que ignora. Confirme sempre relendo `/detail`.
- Sentinelas: `-200` = não mexer; em `temperatureCtl_cmd` mande sempre 4 valores em `nozzles`.
- Sem comando para mover eixos, carregar ou descarregar filamento, baixar ou apagar arquivo.
- Câmera: MJPEG em `http://<ip>:8080/?action=stream`.
- `materialMappings` só vale para `.3mf` e só com `toolId` de 0 a 3; por isso o plugin reescreve o G-code em vez de depender dele.
- Segundo o autor do plugin de referência, o `.gcode.3mf` do Orca sobe mas não inicia ("print file error"); por isso o plugin manda `.gcode` puro.

## Primeiro teste real (em ordem)

1. O plugin carrega? Aparece no diálogo de Plugins, o aviso de permissão mostra rede e pasta temporária, a aba "Creator 5" aparece. Se não, ler `python_*.log`.
2. A aba conecta e mostra temperaturas e slots reais? Luz liga e desliga?
3. O Orca fatia 8 filamentos no perfil de 4 bicos da Creator 5? Guardar o G-code e conferir se sai `T7` e `M104`/`M109 … T7` como o plugin assume. Se o formato for outro, `rewrite_gcode` precisa mudar.
4. Com o agente ligado, o diálogo de impressão sai de "lendo informações" e mostra os 4 slots?
5. O `ams_mapping` chega como lista por filamento? "Último envio" na aba mostra o que foi aplicado.
6. A impressora aceita e imprime o `.gcode` reescrito?
7. Câmera na aba; edição de material/cor do slot (`msConfig_cmd`).

Pontos de atenção no macOS:
- Pasta temporária: `job_temp_grants` declara `$TMPDIR/orcaslicer_model/*` e a variante `/private/...`. Não foi verificado se o Orca do Mac grava o 3MF aí nem se a permissão casa com o caminho real. Sintoma de erro: mensagem "pediu permissão para o plugin ler o arquivo fatiado" no envio.
- O macOS pode pedir permissão de "Rede local" para o OrcaSlicer; sem ela a impressora parece offline.
- A página roda no WebKit, com origem `file://`. A imagem da câmera por `http://` pode ser bloqueada.

## Fontes

- Plugins do OrcaSlicer: https://www.orcaslicer.com/wiki/developer_reference/plugin_development/plugin_development (markdown em github.com/OrcaSlicer/OrcaSlicer_WIKI). Código: github.com/OrcaSlicer/OrcaSlicer, tag `v2.5.4`, pasta `src/slic3r/plugin/`; agente de referência em `MoonrakerPrinterAgent.cpp` e `SnapmakerPrinterAgent.cpp`; fluxo de envio em `PrintJob.cpp` e `SelectMachine.cpp`.
- API da Creator 5: github.com/Parallel-7/flashforge-api-docs (`endpoints/endpoints_creator5_1.9.2.yaml` e a wiki, com a paleta de 24 cores e os 21 materiais).
- Plugin de referência (MIT, não copiado): github.com/ben0551/orca-flashforge-c5.
