import pytest

from spkup.speech_text import normalize_pt_br

# The 12 phrases measured against ElevenLabs Flash v2.5 (issue: TTS reads symbols and numbers).
MEASURED = [
    (
        "Ithalo perguntou na #261 (comentário): no 1º lote, das 12 imagens da etapa de "
        "tomografia nenhuma saiu tomografia (9 montagem).",
        "Ithalo perguntou na 261 (comentário): no primeiro lote, das 12 imagens da etapa de "
        "tomografia nenhuma saiu tomografia (9 montagem).",
    ),
    (
        'Causa: a frase do v1 "moldura, cabeçalho, logotipo ou mais de um exame é montagem".',
        'Causa: a frase do vê um "moldura, cabeçalho, logotipo ou mais de um exame é montagem".',
    ),
    ("Veja a #261 antes de abrir o PR.", "Veja a 261 antes de abrir o PR."),
    ("O tempo médio caiu para 1,5 segundo.", "O tempo médio caiu para 1 vírgula 5 segundo."),
    ("A versão 1.5 já está no ar.", "A versão 1 ponto 5 já está no ar."),
    ("O almoço custou R$ 27,80.", "O almoço custou 27 reais e 80 centavos."),
    ("Atualize para a v1.03.", "Atualize para a vê um ponto zero três."),
    ("A entrega ficou para 11/12/2026.", "A entrega ficou para 11 de dezembro de 2026."),
    ("Começamos às 15h28.", "Começamos às 15 horas e 28."),
    ("A taxa de erro caiu 12,5%.", "A taxa de erro caiu 12 vírgula 5 por cento."),
    ("Abri um PR que muda a API de login.", "Abri um PR que muda a API de login."),
    ("No 1º lote, 9 de 12 saíram errados.", "No primeiro lote, 9 de 12 saíram errados."),
]

EDGES = [
    # "#" before a number reads like a person would; other "#" stay.
    ("O #306 entrou em 91e37aed.", "O número trezentos e seis entrou em 91e37aed."),
    ("Fechei #261 hoje.", "Fechei número duzentos e sessenta e um hoje."),
    ("#261 foi fechada.", "Número duzentos e sessenta e um foi fechada."),
    ("Ok. #100.", "Ok. Número cem."),
    ("#0012 e #19", "Número zero zero um dois e número dezenove"),
    ("Issue #261 e na #261.", "Issue 261 e na 261."),
    ("PR #007", "PR zero zero sete"),
    ("Veja o PR #261.", "Veja o PR 261."),
    ("Veja (#261).", "Veja (número duzentos e sessenta e um)."),
    ("cor #306, color: #123456; #abc e #12a", "cor #306, color: #123456; #abc e #12a"),
    ("https://example.org/#306 e repo#306", "https://example.org/#306 e repo#306"),
    ("[link](#306) e #306-fix", "[link](#306) e #306-fix"),
    ("#1.5 e #12a", "#1 ponto 5 e #12a"),
    ("#1000 e #101", "Número 1000 e número cento e um"),
    ("Use a tag #release e C# no #canal.", "Use a tag #release e C# no #canal."),
    ("Em C# 12 ficou melhor.", "Em C# 12 ficou melhor."),
    # Money, thousands, plurals.
    ("Custa R$ 1.250,00.", "Custa 1250 reais."),
    ("Custa R$ 1250,00.", "Custa 1250 reais."),
    ("Custa R$ 1,00.", "Custa 1 real."),
    ("Custa R$ 0,50.", "Custa 50 centavos."),
    ("São 1.000 itens.", "São 1000 itens."),
    ("Subiu 1,05 ponto.", "Subiu 1 vírgula zero 5 ponto."),
    # Times and dates.
    ("Saio às 1h.", "Saio às 1 hora."),
    ("A partir das 8h.", "A partir das 8 horas."),
    ("Data 31/13/2026 inválida.", "Data 31/13/2026 inválida."),
    # Versions and ordinals.
    ("Saiu a v2.10.3.", "Saiu a vê dois ponto 10 ponto três."),
    ("A 2ª etapa e o 11º item.", "A segunda etapa e o 11º item."),
    ("Pague com PIX.", "Pague com PIX."),
]


@pytest.mark.parametrize(("text", "expected"), MEASURED + EDGES)
def test_normalize_pt_br(text, expected):
    assert normalize_pt_br(text) == expected


def test_plain_text_is_unchanged():
    text = "Olá! Esta é a voz que vai ler o texto selecionado."
    assert normalize_pt_br(text) == text
