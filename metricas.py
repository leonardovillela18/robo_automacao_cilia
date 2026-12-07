"""Métricas locais com campos permitidos; sem dados de conta ou conteúdo de páginas."""
import json
import csv
import uuid
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

ARQUIVO_METRICAS = Path(__file__).resolve().parent / "logs" / "execucoes.jsonl"
RESULTADOS = {
    "sucesso", "cancelado", "interrompido", "erro_browser", "erro_rede",
    "erro_servidor", "credenciais_invalidas", "acesso_negado", "limite_requisicoes",
    "erro_login", "erro_fluxo", "timeout", "erro_fechamento", "erro_interno",
}
RESULTADOS.update({'erro_api', 'configuracao_api', 'autenticacao_api', 'http_api',
                   'resposta_api_invalida', 'consulta_api_recusada', 'nf_nao_encontrada',
                   'nf_ambigua', 'nf_sem_placa'})
RESULTADOS.update({'conferencia_apta', 'conferencia_pendencias', 'falha_conferencia'})
RESULTADOS.add('entrega_enviada')
RESULTADOS.add('entrega_preparada')
RESULTADOS.add('status_impeditivo')
RESULTADOS.update({'entrega_parcial', 'entrega_ja_realizada', 'pecas_pendentes'})

EVENTOS = set('BROWSER_START PAGE_OPEN SESSION_CHECK AUTHENTICATED LOGIN_REQUIRED LOGIN_FILLED LOGIN_SUBMITTED LOGIN_PROCESSING CAPTCHA_REQUIRED CAPTCHA_RELEASED FLOW_CONTINUE COMPANY_SELECTION SESSION_CONFIRMATION CLICK GET_RETRY RECAPTCHA_PRESENT CAPTCHA_CHALLENGE_VISIBLE CAPTCHA_BLOCKING_FLOW INVALID_CREDENTIALS SERVER_ERROR TIMEOUT UNKNOWN ERROR FINISHED'.split())
EVENTOS.update({'PLATE_SEARCH', 'CONFERENCE_OPEN', 'CONFERENCE_SUBMITTED'})
EVENTOS.update({'FREIGHT_OPEN', 'INVOICE_DOWNLOAD_REQUESTED', 'INVOICE_DOWNLOADED'})
ETAPAS = {'INICIO', 'ANTES_LOGIN', 'LOGIN', 'EMPRESA', 'CONFIRMACAO_SESSAO', 'AUTENTICADA', 'PESQUISA_PLACA', 'CONFERENCE'}
ETAPAS.add('FRETE')


def url_segura(url):
    partes = urlsplit(url)
    if partes.hostname != 'sistema.cilia.com.br':
        return 'origem_externa'
    caminho = partes.path if partes.path in {'/', '/users/sign_in', '/users/ask', '/base'} else '/outra_rota'
    return 'https://sistema.cilia.com.br' + caminho


@dataclass
class MetricasExecucao:
    modo_navegador: str = 'persistente'
    anonimo: bool = False
    execucao: str = field(default_factory=lambda: uuid.uuid4().hex)
    etapa: str = 'INICIO'
    estado: str = 'UNKNOWN'
    goto_count: int = 0
    cookies_cilia_presentes: bool | None = None
    perfil_preexistente: bool | None = None
    requisicoes: int = 0
    reload_count: int = 0
    cliques: int = 0
    confirmacoes: int = 0
    duracao_ate_login: float | None = None
    etapas_captcha: list = field(default_factory=list)
    _eventos: list = field(default_factory=list, repr=False)
    horario: str = field(default_factory=lambda: datetime.now().astimezone().isoformat(timespec="seconds"))
    sessao_reaproveitada: bool | None = None
    login_necessario: bool | None = None
    captcha_apareceu: bool = False
    navegacoes: int = 0
    tentativas_login: int = 0
    requisicoes_autenticacao: int = 0
    resultado: str = "erro_interno"
    etapas_concluidas: list[str] = field(default_factory=list)
    status_percorridos: list[str] = field(default_factory=list)
    _inicio: float = field(default_factory=time.monotonic, repr=False)
    _duracao: float | None = field(default=None, repr=False)

    @contextmanager
    def observar(self, page):
        page._metricas_cilia = self
        def navegou(frame):
            if frame == page.main_frame and frame.url != "about:blank":
                self.navegacoes += 1

        def requisicao(request):
            self.requisicoes += 1
            url = urlsplit(request.url)
            if request.method == "POST" and url.netloc == "sistema.cilia.com.br" and url.path in (
                "/api/users/sign_in", "/users/sign_in",
            ):
                self.requisicoes_autenticacao += 1

        page.on("framenavigated", navegou)
        page.on("request", requisicao)
        try:
            yield
        finally:
            page.remove_listener("framenavigated", navegou)
            page.remove_listener("request", requisicao)
            del page._metricas_cilia

    def evento(self, nome, *, etapa=None, url=None):
        if nome not in EVENTOS:
            raise ValueError('Evento desconhecido')
        if etapa is not None:
            if etapa not in ETAPAS:
                raise ValueError('Etapa desconhecida')
            self.etapa = etapa
        registro = {'execucao': self.execucao, 'horario': datetime.now().astimezone().isoformat(timespec='milliseconds'),
                    'segundos': round(time.monotonic()-self._inicio, 3), 'evento': nome, 'etapa': self.etapa,
                    'goto_count': self.goto_count, 'reload_count': self.reload_count,
                    'login_attempts': self.tentativas_login, 'cliques': self.cliques,
                    'requisicoes': self.requisicoes, 'sessao_reaproveitada': self.sessao_reaproveitada}
        if url is not None:
            registro['url'] = url_segura(url)
        self._eventos.append(registro)
        if nome != 'FINISHED':
            print(f"[FLOW] {registro['horario']} {nome} etapa={self.etapa}", flush=True)

    def mudar_estado(self, estado):
        if estado != self.estado:
            self.estado = estado
            self.evento(estado if estado in EVENTOS else 'UNKNOWN')

    def finalizar(self, resultado):
        self.resultado = resultado if resultado in RESULTADOS else "erro_interno"
        if self._duracao is None:
            self._duracao = round(time.monotonic() - self._inicio, 3)
            self.evento('FINISHED')

    @property
    def finalizada(self):
        return self._duracao is not None

    def resumo(self, numero_nf=None, *, interrompida=False):
        segundos = round(self._duracao or 0)
        minutos, segundos = divmod(segundos, 60)
        verbos = {
            'entrega_enviada': 'para terminar o processo',
            'entrega_preparada': 'para preparar a entrega',
        }
        acao = 'até a interrupção' if interrompida else verbos.get(self.resultado, 'até encerrar a execução')
        status = ', '.join(dict.fromkeys(self.status_percorridos)) or 'nenhum'
        etapas = ' → '.join(self.etapas_concluidas) or 'nenhuma concluída'
        identificacao = ''
        if numero_nf:
            situacao = ('interrompida' if interrompida else {
                'entrega_enviada': 'processo concluído',
                'entrega_parcial': 'entrega parcial',
                'entrega_ja_realizada': 'entrega na oficina confirmada',
                'pecas_pendentes': 'peças pendentes',
                'entrega_preparada': 'entrega preparada',
                'sucesso': 'consulta concluída',
                'conferencia_apta': 'conferência concluída',
            }.get(self.resultado, 'processo não concluído'))
            identificacao = f'NF {numero_nf} — {situacao}.\n'
        return (identificacao + f'Robô demorou {minutos}:{segundos:02d} min {acao}.\n'
                f'Status percorridos: {status}.\n'
                f'Etapas concluídas: {etapas}.')

    def salvar(self, arquivo=None):
        if self._duracao is None:
            self.finalizar(self.resultado)
        # Lista explícita: atributos extras nunca entram no arquivo.
        dados = {
            "versao_fluxo": "interacoes_visiveis_v3",
            "modo_navegador": self.modo_navegador,
            "anonimo": self.anonimo,
            "execucao": self.execucao,
            "cookies_cilia_presentes": self.cookies_cilia_presentes,
            "perfil_preexistente": self.perfil_preexistente,
            "requisicoes": self.requisicoes,
            "goto_count": self.goto_count,
            "reload_count": self.reload_count,
            "cliques": self.cliques,
            "confirmacoes": self.confirmacoes,
            "duracao_ate_login": self.duracao_ate_login,
            "etapas_captcha": '|'.join(self.etapas_captcha),
            "horario": self.horario,
            "sessao_reaproveitada": self.sessao_reaproveitada,
            "login_necessario": self.login_necessario,
            "captcha_apareceu": self.captcha_apareceu,
            "navegacoes": self.navegacoes,
            "tentativas_login": self.tentativas_login,
            "requisicoes_autenticacao": self.requisicoes_autenticacao,
            "duracao_segundos": self._duracao,
            "status_percorridos": '|'.join(self.status_percorridos),
            "etapas_concluidas": '|'.join(self.etapas_concluidas),
            "resultado": self.resultado,
        }
        destino = Path(arquivo) if arquivo is not None else ARQUIVO_METRICAS
        destino.parent.mkdir(parents=True, exist_ok=True)
        with destino.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(dados, ensure_ascii=False) + "\n")
        csv_destino = destino.parent / 'automation_metrics.csv'
        if csv_destino.exists() and csv_destino.stat().st_size:
            with csv_destino.open(encoding='utf-8', newline='') as stream:
                reader = csv.DictReader(stream)
                campos_anteriores = reader.fieldnames
                anteriores = list(reader) if campos_anteriores != list(dados) else None
            if anteriores is not None:
                # Migra o cabeçalho sem misturar colunas e preserva dados anteriores.
                campos = list(dados) + [c for c in campos_anteriores if c not in dados]
                temporario = csv_destino.with_suffix('.csv.tmp')
                with temporario.open('w', encoding='utf-8', newline='') as stream:
                    writer = csv.DictWriter(stream, fieldnames=campos)
                    writer.writeheader()
                    writer.writerows(anteriores)
                temporario.replace(csv_destino)
            else:
                campos = list(dados)
        else:
            campos = list(dados)
        cabecalho = not csv_destino.exists() or csv_destino.stat().st_size == 0
        with csv_destino.open('a', encoding='utf-8', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=campos)
            if cabecalho:
                writer.writeheader()
            writer.writerow(dados)
        with (destino.parent / 'automation_events.jsonl').open('a', encoding='utf-8') as stream:
            for evento in self._eventos:
                stream.write(json.dumps(evento, ensure_ascii=False) + '\n')
        return destino
