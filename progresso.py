"""Acompanhamento de esperas sem acessar rede, documentos ou navegador."""
from contextlib import contextmanager
from threading import Event, Thread
from time import monotonic


@contextmanager
def acompanhar_etapa(rotulo, *, intervalo=10):
    if intervalo <= 0:
        raise ValueError('Intervalo de acompanhamento deve ser positivo.')
    inicio = monotonic()
    parar = Event()
    print(f'[PROGRESSO] Iniciando: {rotulo}', flush=True)

    def acompanhar():
        while not parar.wait(intervalo):
            print(f'[PROGRESSO] Aguardando: {rotulo} ({monotonic() - inicio:.1f}s)', flush=True)

    monitor = Thread(target=acompanhar, daemon=True)
    monitor.start()
    try:
        yield
    finally:
        parar.set()
        monitor.join()
        print(f'[PROGRESSO] Etapa encerrada: {rotulo} ({monotonic() - inicio:.1f}s)', flush=True)
