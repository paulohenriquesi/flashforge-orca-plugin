# Plugin OrcaSlicer para a FlashForge Creator 5

Plugin Python para o OrcaSlicer que acrescenta:

- uma aba **Creator 5** com status ao vivo, temperaturas dos 4 bicos e da mesa, luz, velocidade, ventoinhas, offset Z, controle da impressão, os 4 slots de filamento, arquivos na impressora e câmera;
- **mapeamento de filamentos no envio**: você diz que o filamento 8 do Orca é o slot 4 da impressora, e o plugin troca os números de ferramenta no G-code antes de enviar (`T7` vira `T3`).

Fala com a impressora pela API local (HTTP, porta 8898, modo LAN). A API não é oficial.

> **Estado: experimental.** A versão 0.1.0 passou nos testes com uma impressora simulada, mas ainda não foi usada dentro do OrcaSlicer nem numa Creator 5 real. Faça o primeiro teste com uma peça pequena e fique por perto.

## Requisitos

- OrcaSlicer 2.5.4 ou mais novo (com sistema de plugins Python).
- Creator 5 ou 5 Pro com o modo LAN ligado; IP, número de série e check code da impressora.

## Instalar

Copie `creator5/creator5.py` para a pasta de plugins do OrcaSlicer, dentro de uma pasta chamada `creator5`:

| Sistema | Destino |
|---|---|
| Windows | `%APPDATA%\OrcaSlicer\orca_plugins\creator5\creator5.py` |
| macOS | `~/Library/Application Support/OrcaSlicer/orca_plugins/creator5/creator5.py` |

Abra o OrcaSlicer, vá ao diálogo de Plugins e habilite "Creator 5". Também dá para usar "Install local plugin" e apontar para o arquivo.

## Configurar

1. Na aba Creator 5, preencha IP, número de série e check code e clique em "Salvar e conectar". Responda Sim ao pedido de permissão de rede.
2. Para o botão Imprimir do Orca usar o plugin:
   - no preset da impressora, informe o IP dela como host;
   - Preferências → Desenvolvedor → Recursos experimentais → "Use printer agents instead of print hosts";
   - Configurações da impressora → Informações básicas → Avançado → Printer Agent → "FlashForge Creator 5 (plugin)".
3. Reinicie o OrcaSlicer.

No diálogo de impressão, clique em cada filamento para escolher o slot. A tabela "Mapeamento de filamentos" na aba cobre o que o diálogo não definir, ou vale sempre, conforme a opção "Quem decide".

## Testes

```sh
python3 tests/run_tests.py
```

Não precisa do OrcaSlicer nem da impressora. `python3 tests/serve_page.py` abre a aba num navegador comum, ligada a uma impressora simulada.

## Créditos

- Documentação da API local: [Parallel-7/flashforge-api-docs](https://github.com/Parallel-7/flashforge-api-docs).
- Referência de estudo: [ben0551/orca-flashforge-c5](https://github.com/ben0551/orca-flashforge-c5).

Licença MIT. Projeto sem vínculo com a FlashForge nem com o OrcaSlicer.
