"""Ritmo visual solicitado pelo usuário; não altera a identificação do navegador."""
import random


def pausar(page):
    # Pausa de apresentação solicitada; as verificações nativas continuam ativas.
    page.wait_for_timeout(1000)


def posicao_interna(elemento):
    medidas = elemento.evaluate('e => ({largura:e.clientWidth, altura:e.clientHeight})')
    if medidas['largura'] <= 0 or medidas['altura'] <= 0:
        return None  # Elementos inline podem não ter clientWidth; usar clique nativo.
    return {'x': random.uniform(0.25, 0.75) * medidas['largura'],
            'y': random.uniform(0.25, 0.75) * medidas['altura']}


def clicar_visivel(page, elemento):
    pausar(page)
    elemento.wait_for(state='visible')
    elemento.scroll_into_view_if_needed()
    posicao = posicao_interna(elemento)
    # Hover e clique preservam hit testing/actionability. Sem force ou clique JS.
    elemento.hover(position=posicao)
    elemento.click(position=posicao)


def digitar_visivel(page, elemento, texto, clicar):
    clicar(page, elemento)
    elemento.fill(texto)


def preencher(page, elemento, texto, clicar):
    if getattr(page, '_interacoes_visiveis', False):
        digitar_visivel(page, elemento, texto, clicar)
    else:
        elemento.fill(texto)
