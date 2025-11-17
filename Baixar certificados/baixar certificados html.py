import requests
from bs4 import BeautifulSoup
import sys
import os
import tkinter as tk
from tkinter import messagebox
import winreg
from pathlib import Path
import re
import urllib3
import logging
from datetime import datetime, date
import locale

# Configuração de Log para silenciar avisos de SSL
logging.getLogger("urllib3").setLevel(logging.WARNING)
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
os.environ["TQDM_DISABLE"] = "1"

# Mapeamento de meses em português (necessário para parsing da coluna 4)
MONTH_MAP = {
    'janeiro': 1, 'fevereiro': 2, 'março': 3, 'abril': 4, 'maio': 5, 'junho': 6,
    'julho': 7, 'agosto': 8, 'setembro': 9, 'outubro': 10, 'novembro': 11, 'dezembro': 12
}

# --- Classes de Utilidade ---

class MoodleUtils:
    @staticmethod
    def completar_url(base_url, url_parcial):
        return url_parcial if url_parcial.startswith("http") else f"{base_url}/{url_parcial.lstrip('/')}"

    @staticmethod
    def limpar_nome(texto):
        # Remove caracteres problemáticos para nomes de arquivo
        return texto.replace("/", "_").replace("\\", "_").replace(":", "_").replace("*", "_").strip()

class Curso:
    def __init__(self, nome, url, categoria):
        self.nome = nome
        self.url = url
        self.categoria = categoria
        self.pasta = MoodleUtils.limpar_nome(nome)

# --- Moodle Extractor (Core) ---

class MoodleExtractor:
    BASE_URL = "https://www.gitevirtual.intraer" 

    def __init__(self, username, password):
        self.username = username
        self.password = password
        self.session = requests.Session()
        
        # Define a pasta base de saída para a pasta Downloads
        if os.name == 'nt':
            sub_key = r'SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders'
            downloads_guid = '{374DE290-123F-4565-9164-39C4925E467B}'
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub_key) as key:
                    self.pasta_base_saida = winreg.QueryValueEx(key, downloads_guid)[0]
            except Exception:
                self.pasta_base_saida = os.path.join(os.path.expanduser('~'), 'Downloads')
        else:
            self.pasta_base_saida = os.path.join(os.path.expanduser('~'), 'Downloads')
            
        print("Inicializando Moodle Extractor (Modo Certificado).")

    # --- Métodos de Data e Serviço ---

    def _parse_portuguese_date(self, date_string) -> date:
        """
        Converte string de data da coluna 'Data de emissão' (Ex: '12 setembro 2025, 21:38') para datetime.date.
        """
        date_part = date_string.split(',')[0].strip() # "12 setembro 2025"
        
        try:
            # Tenta parsing com locale (se configurado corretamente)
            return datetime.strptime(date_part, '%d %B %Y').date()
        except ValueError:
            # Fallback usando o mapa de meses
            parts = date_part.split()
            if len(parts) == 3:
                day_str, month_name, year_str = parts
                month_name_lower = month_name.lower()
                
                if month_name_lower in MONTH_MAP:
                    day = int(day_str)
                    month = MONTH_MAP[month_name_lower]
                    year = int(year_str)
                    return date(year, month, day)
                
            raise ValueError(f"Formato de data inesperado na coluna de emissão: '{date_string}'")

    def acessar_url(self, url):
        """Faz um GET na URL usando a sessão, ignorando SSL."""
        try:
            response = self.session.get(url, timeout=30, verify=False) 
            response.raise_for_status()
            return response.text
        except requests.exceptions.RequestException as e:
            raise Exception(f"[ERRO] Falha ao acessar {url}: {e}")

    # --- Login e Navegação ---
    
    def login(self):
        print("[1] Fazendo login com Requests...")
        login_url = f"{self.BASE_URL}/login/index.php"
        
        try:
            login_page = self.acessar_url(login_url)
            login_soup = BeautifulSoup(login_page, "html.parser")
        except Exception as e:
            raise Exception(f"[ERRO] Falha ao acessar a página de login: {e}")

        logintoken_input = login_soup.find("input", {"name": "logintoken"})
        logintoken = logintoken_input.get('value', '') if logintoken_input else ''
        
        payload = {
            'username': self.username,
            'password': self.password,
            'logintoken': logintoken,
        }
        
        response = self.session.post(login_url, data=payload, allow_redirects=True, verify=False)
        
        if "/login/index.php" in response.url or login_soup.find(class_='loginerr'):
            raise Exception("[ERRO] Falha no login. Verifique seu usuário e senha.")
        
        print("[2] Login realizado com sucesso.")
            
    def encerrar_sessao(self):
        self.session.close()
        print("[FIM] Sessão encerrada.")

    def listar_cursos_categorias(self):
        print("[3] Acessando categorias de cursos para listagem...")
        
        pagina_cursos = self.acessar_url(f"{self.BASE_URL}/course/index.php")
        soup_cursos = BeautifulSoup(pagina_cursos, 'html.parser')
        
        categorias_alvo = ["Cursos EAD", "Cursos Presenciais", "CPT"]
        todos_cursos = []

        for categoria in categorias_alvo:
            link_categoria = soup_cursos.find("a", string=lambda s: s and categoria in s)
            if link_categoria:
                html_categoria = self.acessar_url(MoodleUtils.completar_url(self.BASE_URL, link_categoria['href']))
                soup_categoria = BeautifulSoup(html_categoria, 'html.parser')
                
                cursos_links = soup_categoria.find_all("a", class_="aalink", href=True)
                for curso_link in cursos_links:
                    nome_curso = curso_link.get_text(strip=True)
                    url_curso = MoodleUtils.completar_url(self.BASE_URL, curso_link['href'])
                    todos_cursos.append(Curso(nome_curso, url_curso, categoria))

        if not todos_cursos:
            raise Exception("[ERRO] Nenhum curso encontrado na listagem.")

        return todos_cursos

    # --- Lógica de Download de Certificados ---
    
    def obter_link_certificado(self, curso_url):
        """Busca o tile 'Certificado' no curso e retorna o href da seção."""
        print(f"    - Buscando tile 'Certificado' em: {curso_url}")
        
        try:
            html_curso = self.acessar_url(curso_url)
            curso_soup = BeautifulSoup(html_curso, 'html.parser')
        except Exception as e:
            print(f"    - [ERRO] Falha ao acessar a página do curso: {e}")
            return None
        
        tiles = curso_soup.find_all("a", class_="tile-link", href=True)
        
        for tile in tiles:
            texto_tile = tile.get_text(strip=True)
            if "Certificado" in texto_tile:
                link_certificado = MoodleUtils.completar_url(self.BASE_URL, tile['href'])
                return link_certificado
        
        print("    - [AVISO] Tile com o título 'Certificado' não encontrado.")
        return None

    def baixar_arquivo_certificado(self, url_download, pasta_destino, nome_arquivo):
        """Faz o download do certificado PDF e o salva."""
        Path(pasta_destino).mkdir(parents=True, exist_ok=True)
        
        nome_final = f"{nome_arquivo}.pdf"
        caminho_final_destino = Path(pasta_destino) / nome_final

        print(f"    - Tentando baixar PDF do Certificado: {nome_final}")

        try:
            # Requisição GET para o link view.php (esperando o PDF)
            response_download = self.session.get(
                url_download, 
                verify=False, 
                stream=True,
                timeout=60 
            )
            
            response_download.raise_for_status()

            content_type = response_download.headers.get('content-type', '').lower()
            
            if 'pdf' not in content_type and 'octet-stream' not in content_type:
                 print(f"    - [AVISO] O link final não retornou um PDF. Conteúdo: {content_type}. Download pode ter falhado.")
                 return

            with open(caminho_final_destino, 'wb') as f:
                for chunk in response_download.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
            
            print(f"    - [SUCESSO] Certificado PDF salvo em '{caminho_final_destino}'")

        except requests.exceptions.RequestException as e:
            print(f"    - [ERRO] Falha ao baixar o arquivo: {e}")
            
    def extrair_codigos_do_html(self, html_content):
        """Processa o conteúdo HTML e extrai Nome (0), Data (4) e Código (5)."""
        soup = BeautifulSoup(html_content, 'html.parser')
        # Retorna uma lista de tuplas (nome, data_emissao_str, codigo)
        dados_certificados = []
        
        tabela = soup.find('table')
        
        if not tabela:
            print("    - [AVISO] Tabela não encontrada no HTML de exportação.")
            return dados_certificados

        linhas = tabela.find_all('tr')
        
        # Ignora a primeira linha (cabeçalho)
        for linha in linhas[1:]:
            colunas = linha.find_all('td')
            # O Nome está na primeira coluna (0), Data na quinta (4) e Código na sexta (5)
            if len(colunas) >= 6:
                nome = colunas[0].get_text(strip=True)
                data_emissao_str = colunas[4].get_text(strip=True)
                codigo = colunas[5].get_text(strip=True)
                if codigo and nome:
                    # Salva a tupla (nome, data_emissao_str, codigo)
                    dados_certificados.append((nome, data_emissao_str, codigo))
        
        return dados_certificados

    def iniciar_download_certificados(self, lista_cursos, data_inicial_filtro: date, data_final_filtro: date):
        """
        Navega, exporta a lista de códigos como HTML, extrai os dados, filtra por data 
        e inicia o download dos PDFs.
        """
        print(f"\n[FILTRO] Aplicando filtro de datas: {data_inicial_filtro.strftime('%d/%m/%Y')} até {data_final_filtro.strftime('%d/%m/%Y')}")

        for curso in lista_cursos:
            print(f"\n[DEMANDA] Processando Certificado para o curso: {curso.nome}")
            
            # 0. Acessa o link da seção "Certificado"
            link_secao_certificado = self.obter_link_certificado(curso.url)
            if not link_secao_certificado:
                continue

            try:
                html_secao = self.acessar_url(link_secao_certificado)
                secao_soup = BeautifulSoup(html_secao, 'html.parser')
            except Exception as e:
                print(f"    - [ERRO] Falha ao acessar a seção de certificado: {e}")
                continue

            # 1. Encontrar o link com class="clickable-region"
            link_clickable = secao_soup.find("a", class_="clickable-region", href=True)

            if not link_clickable:
                print("    - [AVISO] Link 'clickable-region' não encontrado.")
                continue

            url_cert_page = MoodleUtils.completar_url(self.BASE_URL, link_clickable['href'])
            print(f"    - Página do Módulo Certificado encontrada: {url_cert_page}")
            
            # 2. Acessar a página do Coursecertificate (que tem o formulário de exportação)
            try:
                html_cert_page = self.acessar_url(url_cert_page)
                soup_cert_page = BeautifulSoup(html_cert_page, 'html.parser')
            except Exception as e:
                print(f"    - [ERRO] Falha ao acessar a página do Coursecertificate: {e}")
                continue
            
            # 3. Simular o POST de download do HTML
            form_download = soup_cert_page.find("form", method="post")
            
            if not form_download:
                print("    - [AVISO] Formulário de download de lista de certificados não encontrado.")
                continue
                
            action_url = url_cert_page
            
            # Montar os dados do formulário:
            form_data = {}
            for input_tag in form_download.find_all('input'):
                name = input_tag.get('name')
                value = input_tag.get('value', '') 
                if name:
                    form_data[name] = value
                    
            form_data['download'] = 'html' 
            
            print("    - Enviando requisição POST para baixar a lista de códigos em HTML...")

            try:
                response_download_html = self.session.post(
                    action_url, 
                    data=form_data, 
                    verify=False, 
                    timeout=60 
                )
                response_download_html.raise_for_status()

                html_content = response_download_html.text
                
                # 4. Extrair os dados (nome, data e código) do HTML
                # Recebe lista de tuplas (nome_aluno, data_emissao_str, codigo)
                dados_certificados = self.extrair_codigos_do_html(html_content)
                
                if not dados_certificados:
                    print("    - [AVISO] Não foi possível extrair dados de certificado do arquivo HTML. A tabela pode estar vazia.")
                    continue
                
                # NOVO: Filtragem por Data
                dados_filtrados = []
                for nome_aluno, data_emissao_str, codigo in dados_certificados:
                    try:
                        data_emissao = self._parse_portuguese_date(data_emissao_str)
                        # O filtro verifica se a data de emissão está DENTRO do intervalo escolhido
                        if data_inicial_filtro <= data_emissao <= data_final_filtro:
                            dados_filtrados.append((nome_aluno, codigo))
                    except ValueError as ve:
                        print(f"    - [ALERTA] Data inválida '{data_emissao_str}' para {nome_aluno}: {ve}. Ignorando este registro.")
                        continue
                        
                if not dados_filtrados:
                    print("    - [AVISO] Nenhum certificado encontrado no intervalo de datas especificado para este curso.")
                    continue
                    
                print(f"    - {len(dados_filtrados)} certificado(s) filtrado(s) e pronto(s) para download.")
                
                # 5. Iterar e baixar cada PDF
                
                pasta_destino = str(Path(self.pasta_base_saida) / curso.pasta)

                # Itera sobre (nome_aluno, codigo)
                for i, (nome_aluno, codigo) in enumerate(dados_filtrados, 1): 
                    # Constrói a URL final de download (view.php)
                    url_download_pdf = f"{self.BASE_URL}/admin/tool/certificate/view.php?code={codigo}"
                    
                    # Nome do arquivo: Inclui o nome do aluno
                    nome_certificado = MoodleUtils.limpar_nome(f"{curso.nome}_{nome_aluno}_Certificado_{codigo}")

                    print(f"    - Certificado #{i} pronto para download: {url_download_pdf}")

                    # Inicia o download
                    self.baixar_arquivo_certificado(url_download_pdf, pasta_destino, nome_certificado)
                
            except requests.exceptions.RequestException as e:
                print(f"    - [ERRO] Falha ao simular o POST para download da lista HTML: {e}")


# --- Interface Gráfica (Chamada Principal) ---

def iniciar_interface_grafica():
    
    def validar_e_obter_datas(data_str, nome_campo) -> date:
        data_str = data_str.strip()
        if not data_str:
            return None # Permite datas em branco para não-filtragem
        try:
            # Espera o formato DD/MM/YYYY
            return datetime.strptime(data_str, '%d/%m/%Y').date()
        except ValueError:
            raise ValueError(f"Formato de data inválido para {nome_campo}. Use DD/MM/YYYY.")

    def executar_login_e_selecao():
        username = entrada_usuario.get().strip()
        password = entrada_senha.get().strip()
        
        # VALIDAR APENAS USUÁRIO/SENHA AQUI
        if not username or not password:
            messagebox.showerror("Erro", "Usuário e senha são obrigatórios.")
            return

        extractor = None
        try:
            extractor = MoodleExtractor(username, password)
            extractor.login()
            janela_login.destroy()

            print("[GUI] Listando cursos...")
            cursos = extractor.listar_cursos_categorias()
            
            # --- JANELA DE SELEÇÃO E FILTRO ---
            janela_selecao = tk.Tk()
            janela_selecao.title("Seleção de Cursos e Filtro de Data")
            janela_selecao.geometry("650x600") # Aumentado para caber o filtro

            # Frame para os campos de filtro de data
            frame_filtro = tk.Frame(janela_selecao)
            frame_filtro.pack(pady=10)
            
            tk.Label(frame_filtro, text="Filtro de Data (DD/MM/YYYY):", font='Arial 10 bold').grid(row=0, column=0, columnspan=4, pady=5)
            
            tk.Label(frame_filtro, text="Data Inicial:").grid(row=1, column=0, padx=5)
            entrada_data_inicial = tk.Entry(frame_filtro, width=15)
            entrada_data_inicial.grid(row=1, column=1, padx=5)
            entrada_data_inicial.insert(0, "01/01/2023") # Sugestão de data inicial
            
            tk.Label(frame_filtro, text="Data Final:").grid(row=1, column=2, padx=5)
            entrada_data_final = tk.Entry(frame_filtro, width=15)
            entrada_data_final.grid(row=1, column=3, padx=5)
            entrada_data_final.insert(0, date.today().strftime('%d/%m/%Y')) # Data de hoje

            tk.Label(janela_selecao, text="Selecione os cursos desejados para baixar o certificado:").pack(pady=5)

            # Frame para a lista de cursos
            frame_lista = tk.Frame(janela_selecao)
            frame_lista.pack(fill=tk.BOTH, expand=True, padx=10, pady=5)

            scrollbar = tk.Scrollbar(frame_lista)
            scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

            lista_cursos = tk.Listbox(frame_lista, selectmode=tk.MULTIPLE, yscrollcommand=scrollbar.set, width=80, height=15) # Altura reduzida
            lista_cursos.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

            scrollbar.config(command=lista_cursos.yview)

            cursos_mapeados = []
            categorias = ["Cursos EAD", "Cursos Presenciais", "CPT"]
            for categoria in categorias:
                lista_cursos.insert(tk.END, f"--- {categoria} ---")
                for curso in [c for c in cursos if c.categoria == categoria]:
                    lista_cursos.insert(tk.END, curso.nome)
                    cursos_mapeados.append(curso)

            def executar_download():
                # 1. Obter e validar as datas
                try:
                    data_inicial = validar_e_obter_datas(entrada_data_inicial.get(), "Data Inicial")
                    data_final = validar_e_obter_datas(entrada_data_final.get(), "Data Final")
                    
                    if data_inicial is None:
                        data_inicial = date(1900, 1, 1)
                    if data_final is None:
                        data_final = date.today()
                        
                    if data_inicial > data_final:
                        raise ValueError("A Data Inicial não pode ser posterior à Data Final.")
                    
                except ValueError as e:
                    messagebox.showerror("Erro de Data", str(e))
                    return
                    
                # 2. Obter cursos selecionados
                selecionados_indices = lista_cursos.curselection() 
                selecionados = []
                for i in selecionados_indices:
                    item = lista_cursos.get(i)
                    if item.startswith("---"):
                        continue
                    for curso in cursos_mapeados:
                        if curso.nome == item:
                            selecionados.append(curso)
                            break

                if not selecionados:
                    messagebox.showerror("Erro", "Nenhum curso selecionado.")
                    return

                janela_selecao.destroy()
                
                try:
                    # 3. Executar o download com os filtros de data
                    extractor.iniciar_download_certificados(selecionados, data_inicial, data_final)
                    messagebox.showinfo("Concluído", "Download de Certificados finalizado! Verifique o console e a pasta Downloads.")
                        
                except Exception as proc_e:
                    messagebox.showerror("Erro de Processamento", str(proc_e))
                finally:
                    extractor.encerrar_sessao()
                
            tk.Button(janela_selecao, 
                      text="Iniciar Download de Certificados", 
                      command=executar_download).pack(pady=10)

            janela_selecao.mainloop()

        except Exception as e:
            messagebox.showerror("Erro", str(e))
            if extractor:
                extractor.encerrar_sessao()

    # --- Janela de Login (APENAS Login) ---
    janela_login = tk.Tk()
    janela_login.title("Download de Certificados Moodle")
    janela_login.geometry("400x200") # Tamanho reduzido
    
    # Campos de Usuário e Senha
    tk.Label(janela_login, text="Usuário:").pack(pady=5)
    entrada_usuario = tk.Entry(janela_login, width=30)
    entrada_usuario.pack(pady=5)

    tk.Label(janela_login, text="Senha:").pack(pady=5)
    entrada_senha = tk.Entry(janela_login, show="*", width=30)
    entrada_senha.pack(pady=5)
    
    tk.Button(janela_login, text="Fazer Login e Listar Cursos", command=executar_login_e_selecao).pack(pady=15)

    janela_login.mainloop()

if __name__ == "__main__":
    iniciar_interface_grafica()