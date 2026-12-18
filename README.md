# DiskLens

Explorador local de peso de arquivos para Windows que varre discos inteiros ou pastas específicas e organiza **todos os arquivos do mais pesado ao mais leve** em uma interface web moderna e rápida — **sem dependências externas**.

## Recursos

- **Varredura de todo o PC ou pastas específicas**: selecione um ou mais discos (`C:\`, `D:\`, etc.), atalhos rápidos (`Downloads`, `Documentos`, `AppData`) ou qualquer pasta, com **barra de progresso em porcentagem** em tempo real.
- **Ranking completo (Mais pesado → Mais leve)**: paginação rápida, busca por nome/caminho, filtros por categoria, extensão, disco e tamanho mínimo.
- **Arquivos Desnecessários (Limpeza)**: detecta temporários, caches de apps/navegadores, logs grandes, caches de desenvolvimento e instaladores antigos em `Downloads` com nível de segurança (*Seguro remover* vs *Revisar antes*) e envio em lote para a Lixeira.
- **Árvore de Pastas**: navegue pelas pastas mais pesadas com barra proporcional de uso.
- **Mapa Visual (Treemap)**: visualize os 40 maiores arquivos ou pastas proporcionalmente.
- **Ações seguras**: abra o local do arquivo no Windows Explorer, copie o caminho ou envie para a Lixeira com confirmação (pastas críticas do sistema são sempre protegidas).

## Como baixar e usar

### Opção 1: Executável pronto (`DiskLens.exe`) — sem precisar instalar Python
1. Acesse a aba **Releases** deste repositório no GitHub e baixe o `DiskLens.exe`.
2. Execute o `DiskLens.exe` — a interface abrirá automaticamente no navegador em `http://127.0.0.1:8765`.

### Opção 2: Rodar pelo código-fonte (Windows + Python 3.10+)
1. Baixe o projeto clicando em **Code → Download ZIP** (ou clone via Git):
   ```powershell
   git clone https://github.com/OtavioAPrado/disk-lens.git
   cd disk-lens
   ```
2. Dê um duplo clique em **`Iniciar DiskLens.bat`**, ou execute no terminal:
   ```powershell
   python app.py
   ```
3. A interface abrirá automaticamente no navegador em `http://127.0.0.1:8765`.

## Testes

```powershell
python -m unittest -v test_disk_lens.py
```

## Licença

Distribuído sob a licença [MIT](LICENSE).
