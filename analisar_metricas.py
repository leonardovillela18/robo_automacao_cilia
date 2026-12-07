"""Resumo de execuções reais registradas localmente; não gera dados de exemplo."""
import argparse
import csv
from pathlib import Path

PADRAO = Path(__file__).resolve().parent / 'logs' / 'automation_metrics.csv'


def resumir(linhas):
    registros = list(linhas)
    verdadeiro = lambda valor: str(valor).lower() == 'true'
    return {
        'Execuções': len(registros),
        'Sessão reutilizada': sum(verdadeiro(r.get('sessao_reaproveitada')) for r in registros),
        'Logins necessários': sum(verdadeiro(r.get('login_necessario')) for r in registros),
        'CAPTCHAs': sum(verdadeiro(r.get('captcha_apareceu')) for r in registros),
        'CAPTCHA no login': sum('LOGIN' in r.get('etapas_captcha', '').split('|') for r in registros),
        'CAPTCHA antes do login': sum('ANTES_LOGIN' in r.get('etapas_captcha', '').split('|') for r in registros),
        'CAPTCHA na empresa': sum('EMPRESA' in r.get('etapas_captcha', '').split('|') for r in registros),
        'CAPTCHA na confirmação': sum('CONFIRMACAO_SESSAO' in r.get('etapas_captcha', '').split('|') for r in registros),
        'CAPTCHA com sessão reutilizada': sum(verdadeiro(r.get('captcha_apareceu')) and verdadeiro(r.get('sessao_reaproveitada')) for r in registros),
        'Sessão não determinada': sum(r.get('sessao_reaproveitada') not in ('True', 'False') for r in registros),
        'Erros': sum(r.get('resultado') not in ('sucesso', 'cancelado', 'interrompido') for r in registros),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--arquivo', type=Path, default=PADRAO)
    args = parser.parse_args()
    if not args.arquivo.exists():
        print('Ainda não há métricas registradas nesse arquivo.')
        return 0
    try:
        with args.arquivo.open(encoding='utf-8', newline='') as stream:
            dados = resumir(csv.DictReader(stream))
    except (OSError, csv.Error, UnicodeError):
        print('Não foi possível ler o arquivo de métricas.')
        return 1
    for nome, valor in dados.items():
        print(f'{nome}: {valor}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
