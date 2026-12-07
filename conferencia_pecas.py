"""Comparação pura, um para um. Não importa navegador nem operações de entrega."""
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re

from notas_conference import normalizar_nome

CENTAVO = Decimal('0.01')
CONFERIDA = 'CONFERIDA'
VALOR = 'DIVERGÊNCIA DE VALOR'
QUANTIDADE = 'DIVERGÊNCIA DE QUANTIDADE'
SEM_NF = 'NÃO ENCONTRADA NA NF'
SEM_CILIA = 'NÃO ENCONTRADA NO CILIA'
AMBIGUA = 'AMBÍGUA'
INSUFICIENTE = 'DADOS INSUFICIENTES'


@dataclass(frozen=True)
class PoliticaComparacao:
    tolerancia: Decimal = Decimal('0.00')
    justificativa: str = ''

    def __post_init__(self):
        try:
            valida = (isinstance(self.tolerancia, Decimal) and self.tolerancia.is_finite()
                      and self.tolerancia >= 0 and self.tolerancia == self.tolerancia.quantize(CENTAVO)
                      and isinstance(self.justificativa, str)
                      and (not self.tolerancia or self.justificativa.strip()))
        except InvalidOperation:
            valida = False
        if not valida:
            raise ValueError('Tolerância deve ser Decimal não negativo em centavos, com justificativa quando diferente de zero.')


@dataclass
class PecaCilia:
    identificador: str | None
    codigo: str | None = None
    descricao: str | None = None
    quantidade: Decimal | None = None
    valor_unitario: Decimal | None = None
    valor_total: Decimal | None = None
    checkbox_marcado: bool | None = None
    checkbox_identificador: str | None = None
    erros_leitura: list[str] = field(default_factory=list)
    valor_exibido: Decimal | None = None


@dataclass
class ItemConferencia:
    situacao: str
    peca: PecaCilia | None = None
    produto: object | None = None
    indice_nf: int | None = None
    motivos: list[str] = field(default_factory=list)
    divergencias: set[str] = field(default_factory=set)

    @property
    def apta_checkbox(self):
        return (self.situacao == CONFERIDA and self.peca is not None
                and self.peca.identificador is not None
                and self.peca.checkbox_marcado is not None
                and self.peca.checkbox_identificador is not None)


def codigo_normalizado(codigo):
    # Só caixa ASCII e espaços externos. Preserva zeros, hífens, letras e espaços internos.
    if not isinstance(codigo, str) or not codigo.strip():
        return None
    return codigo.strip().translate(str.maketrans('abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'))


def decimal_brasileiro(texto, *, monetario=False):
    if not isinstance(texto, str):
        raise ValueError('Valor deve ser texto, nunca float.')
    valor = texto.strip().replace('\u00a0', ' ')
    if monetario and valor.startswith('R$'):
        valor = valor[2:].strip()
    # Ponto é agrupador de milhares no DOM brasileiro; decimal usa vírgula.
    if not re.fullmatch(r'(?:[0-9]+|[1-9][0-9]{0,2}(?:\.[0-9]{3})+)(?:,[0-9]+)?', valor, re.ASCII):
        raise ValueError('Valor brasileiro inválido.')
    try:
        numero = Decimal(valor.replace('.', '').replace(',', '.'))
    except InvalidOperation:
        raise ValueError('Valor brasileiro inválido.') from None
    if not numero.is_finite():
        raise ValueError('Valor não finito.')
    return numero


def _valido(item):
    return (codigo_normalizado(item.codigo) is not None
            and all(isinstance(getattr(item, k), Decimal) and getattr(item, k).is_finite()
                    and getattr(item, k) >= 0
                    for k in ('quantidade', 'valor_unitario', 'valor_total'))
            and item.quantidade > 0)


def _moeda_igual(a, b, politica):
    return abs(a.quantize(CENTAVO, rounding=ROUND_HALF_UP)
               - b.quantize(CENTAVO, rounding=ROUND_HALF_UP)) <= politica.tolerancia


def _descricao_compativel(a, b):
    return not a.descricao or not b.descricao or normalizar_nome(a.descricao) == normalizar_nome(b.descricao)


def _comparar_par(peca, produto, indice, politica):
    motivos, divergencias = [], set()
    if peca.quantidade != produto.quantidade:
        motivos.append('Quantidade diferente.')
        divergencias.add('quantidade')
    for campo in ('valor_unitario', 'valor_total'):
        if not _moeda_igual(getattr(peca, campo), getattr(produto, campo), politica):
            motivos.append(f'{campo} diferente.')
            divergencias.add('valor')
    if not _descricao_compativel(peca, produto):
        motivos.append('Descrições diferentes; revisão complementar necessária.')
        divergencias.add('descricao')
    if not peca.descricao or not produto.descricao:
        motivos.append('Descrição não disponibilizada em ambos os sistemas; comparação complementar não realizada.')
    situacao = (QUANTIDADE if 'quantidade' in divergencias else VALOR if 'valor' in divergencias
                else AMBIGUA if 'descricao' in divergencias else CONFERIDA)
    return ItemConferencia(situacao, peca, produto, indice, motivos, divergencias)


def _matching(arestas, bloqueada=None):
    """Matching máximo bipartido; nenhuma ocorrência da NF é reutilizada."""
    dono = {}
    def aumentar(c, vistos):
        for n in arestas[c]:
            if (c, n) == bloqueada or n in vistos:
                continue
            vistos.add(n)
            if n not in dono or aumentar(dono[n], vistos):
                dono[n] = c
                return True
        return False
    for c in arestas:
        aumentar(c, set())
    return {c: n for n, c in dono.items()}


def comparar_pecas(pecas, produtos, politica=None):
    politica = politica or PoliticaComparacao()
    pecas, produtos = list(pecas), list(produtos)
    if any(codigo_normalizado(item.codigo) is None for item in pecas + produtos):
        return ([ItemConferencia(INSUFICIENTE, p, motivos=['Há códigos ausentes; não é possível provar correspondência ou ausência.']) for p in pecas]
                + [ItemConferencia(INSUFICIENTE, produto=p, indice_nf=i) for i, p in enumerate(produtos)])
    grupos_c, grupos_n = defaultdict(list), defaultdict(list)
    resultado = []
    for peca in pecas:
        codigo = codigo_normalizado(peca.codigo)
        if codigo is None:
            resultado.append(ItemConferencia(INSUFICIENTE, peca, motivos=['Código do Cilia ausente.']))
        else:
            grupos_c[codigo].append(peca)
    for indice, produto in enumerate(produtos):
        codigo = codigo_normalizado(produto.codigo)
        if codigo is None:
            resultado.append(ItemConferencia(INSUFICIENTE, produto=produto, indice_nf=indice,
                                              motivos=['Código da NF ausente.']))
        else:
            grupos_n[codigo].append((indice, produto))
    for codigo in sorted(set(grupos_c) | set(grupos_n)):
        cs, ns = grupos_c[codigo], grupos_n[codigo]
        if not ns:
            resultado.extend(ItemConferencia(SEM_NF if _valido(c) else INSUFICIENTE, c,
                                               motivos=['Nenhuma ocorrência deste código na NF.']) for c in cs)
            continue
        if not cs:
            resultado.extend(ItemConferencia(SEM_CILIA if _valido(n) else INSUFICIENTE,
                                               produto=n, indice_nf=i,
                                               motivos=['Produto sem linha correspondente no Cilia.']) for i, n in ns)
            continue
        if any(not _valido(c) or c.erros_leitura for c in cs) or any(not _valido(n) for _, n in ns):
            resultado.extend(ItemConferencia(INSUFICIENTE, c, motivos=['Grupo com código repetido ou campos obrigatórios incompletos; nenhuma associação presumida.']) for c in cs)
            resultado.extend(ItemConferencia(INSUFICIENTE, produto=n, indice_nf=i,
                                               motivos=['Ocorrência da NF não consumida por grupo incompleto.']) for i, n in ns)
            continue
        # Limita o custo em grupos muito grandes; não transforma incerteza em conferência.
        if len(cs) > 80 or len(ns) > 80:
            resultado.extend(ItemConferencia(AMBIGUA, c, motivos=['Grupo repetido excede limite de análise segura.']) for c in cs)
            resultado.extend(ItemConferencia(AMBIGUA, produto=n, indice_nf=i) for i, n in ns)
            continue
        arestas = {c: [n for n, (_, produto) in enumerate(ns)
                       if cs[c].quantidade == produto.quantidade
                       and _moeda_igual(cs[c].valor_unitario, produto.valor_unitario, politica)
                       and _moeda_igual(cs[c].valor_total, produto.valor_total, politica)
                       and _descricao_compativel(cs[c], produto)]
                   for c in range(len(cs))}
        matching = _matching(arestas)
        # Só confirma arestas presentes em TODO matching máximo.
        fixas = {c: n for c, n in matching.items()
                 if len(_matching(arestas, (c, n))) < len(matching)}
        usados_c, usados_n = set(fixas), set(fixas.values())
        for c, n in fixas.items():
            i, produto = ns[n]
            resultado.append(_comparar_par(cs[c], produto, i, politica))
        rc = [c for c in range(len(cs)) if c not in usados_c]
        rn = [n for n in range(len(ns)) if n not in usados_n]
        if len(rc) == len(rn) == 1:
            i, produto = ns[rn[0]]
            resultado.append(_comparar_par(cs[rc[0]], produto, i, politica))
        elif not rn:
            resultado.extend(ItemConferencia(SEM_NF, cs[c], motivos=['Não há outra ocorrência disponível da NF; itens anteriores não são reutilizados.']) for c in rc)
        elif not rc:
            resultado.extend(ItemConferencia(SEM_CILIA, produto=ns[n][1], indice_nf=ns[n][0]) for n in rn)
        else:
            resultado.extend(ItemConferencia(AMBIGUA, cs[c], motivos=['Várias associações possíveis para este código.']) for c in rc)
            resultado.extend(ItemConferencia(AMBIGUA, produto=ns[n][1], indice_nf=ns[n][0],
                                               motivos=['Ocorrência não associada de forma única.']) for n in rn)
    return resultado


def resumo_itens(itens):
    cilias = [i for i in itens if i.peca is not None]
    return {
        'conferidas': sum(i.situacao == CONFERIDA for i in cilias),
        'divergencias_valor': sum('valor' in i.divergencias for i in cilias),
        'divergencias_quantidade': sum('quantidade' in i.divergencias for i in cilias),
        'nao_encontradas_nf': sum(i.situacao == SEM_NF for i in itens),
        'nao_encontradas_cilia': sum(i.situacao == SEM_CILIA for i in itens),
        'ambiguas': sum(i.situacao == AMBIGUA for i in cilias),
        'ambiguas_nf_sem_associacao': sum(i.situacao == AMBIGUA and i.peca is None for i in itens),
        'dados_insuficientes': sum(i.situacao == INSUFICIENTE for i in cilias),
        'dados_insuficientes_nf_sem_associacao': sum(i.situacao == INSUFICIENTE and i.peca is None for i in itens),
    }
