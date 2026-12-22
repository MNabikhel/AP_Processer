# ruff: noqa: E501  (label and pattern tables read best one per line)
"""The labels the reader looks for, and finding them on the page."""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass

from ..types import (
    Line,
)
from ._common import HELD_BACK, HOLDBACK, PCT, THIS_PERIOD, WORK_THIS_PERIOD


# (regex on plain lowercase text, strength). Regexes match at the label's start.
def _A(letters: str) -> str:
    """An abbreviation printed with or without dots: "gst" matches GST, G.S.T., G. S. T."""
    return r"\.?\s?".join(letters) + r"(?![a-z])\.?"  # may touch a number: OCR prints "GST5%"


_NO = r"(?:no\b\.?|nos?\.|n\s?°|nº|n o\b|#|number|num\b\.?|numero)"

# A bill's charges of the period it is for, and those said to be before the tax ("Total charges this period", "New
# charges before taxes").
_THIS_PERIOD = r"(?:(?:for|in)\s*)?this\s*(?:billing\s*)?(?:period|month|bill)\b"
_BEFORE_TAX = r"\s*\(?\s*(?:before|excl(?:uding|\.)?)\s*(?:sales\s*)?tax(?:es)?"
_PERIOD_CHARGES = re.compile(
    rf"(?:total\s*(?:of\s*)?)?(?:charges\s*{_THIS_PERIOD}|this\s*(?:billing\s*)?(?:period|month)\s*['’]?s?\s*charges)"
)


LABELS: dict[str, list[tuple[str, float]]] = {
    "invoice_number": [
        (rf"invoice\s*{_NO}", 1.0), (r"invoice\s*id\b", 0.95), (rf"inv\.?\s*{_NO}", 0.95),
        (rf"facture\s*{_NO}", 1.0), (r"(?:no|n\s?°|nº|numero|n|#)\.?\s*(?:de\s*)?(?:la\s*)?facture", 1.0),
        # "Facture de location no 4471", "FACTURE DE SERVICE 26-5010" (before the bare "Facture").
        (rf"facture\s*de\s*(?:location|service|transport|credit)\s*(?:{_NO}|(?=:?\s*[a-z]{{0,4}}-?\d[\w/-]{{3}}))", 0.95),
        (rf"bill\s*{_NO}", 0.9), (rf"document\s*{_NO}", 0.85), (r"invoice\s*ref(?:erence)?\b", 0.85),
(rf"credit\s*(?:note|memo)?\s*{_NO}", 0.95), (r"(?:sales|tax|commercial)\s*invoice\b", 0.6), (r"inv(?![a-z])(?![.\s]*(?:date|total|amount))\.?(?![-\d])", 0.55), (rf"note\s*de\s*credit\s*{_NO}", 0.95),
        (rf"statement\s*{_NO}", 0.6), (r"invoice\s*:", 0.7), (r"facture\s*:", 0.7), (r"invoice\b(?!\s*(?:date|total|amount|to\b|period))", 0.45),
        (r"facture\b(?!\s*(?:a\s*:?\s*[a-z]|date|de\s*la|le\b|totale))", 0.45),
        (r"(?:no|n\s?°|nº|n|numero)\.?\s*(?:de\s*)?(?:la\s*)?note\s*de\s*credit", 1.0), (r"credit\s*(?:note|memo)\b(?!\s*(?:date|total))", 0.6), (rf"ref(?:erence)?\.?\s*{_NO}?", 0.3), (r"(?:no\b\.?|n\s?°|nº|#)(?=\s*:?\s*[a-z]{0,3}-?\d)", 0.35),
        # A credit note's title with its number: "Note de crédit 051527-CR", "Avis de crédit AC-104".
        (r"(?:note|avis)\s*de\s*credit(?=\s*[:#]?\s*[a-z]{0,4}-?\d)", 0.6),
        # A Quebec credit note's number: "No de note", "No. de la note", "Avoir no", "N° d'avoir" (B-1541).
        (r"(?:no|n\s?°|nº|numero)\.?\s*(?:de\s*)?(?:la\s*)?note\b(?!\s*(?:de\s*(?:livraison|frais|service)))", 0.85),
        (rf"avoir\s*{_NO}", 0.95), (r"(?:no|n\s?°|nº|numero)\.?\s*(?:de\s*)?(?:d\s*['’]?\s*)?avoir\b", 0.95),
    ],
    "po_number": [
        (r"p\.?\s?o\.?\s*/\s*b\.?\s?c\b\.?", 0.95),  # "PO / BC": the bon de commande, not the province
        (r"p(?:\.|\s?/)?\s?o\.?(?![-\d])\s*(?!box\b|b\.?\s?p)(?:no\b\.?|#|number|n\s?°)?", 0.9), (r"purchase\s*order(?:\s*" + _NO + ")?", 1.0),
        (r"(?:your|customer|cust\.?|client)\s*(?:order|p(?:\.|\s?/)?\s?o\.?)(?:\s*" + _NO + ")?", 0.95),
        (r"(?:votre\s*)?bon\s*de\s*commande(?:\s*" + _NO + ")?", 1.0), (r"buyer\s*(?:['’]?\s*s)?\s*(?:order|p(?:\.|\s?/)?\s?o\.?)(?:\s*" + _NO + ")?", 0.95), (r"(?:no|n\s?°|nº|n)\.?\s*(?:de\s*)?(?:bon\s*de\s*)?commande(?:\s*client\b)?", 0.95),
        (r"commande\s*(?:client|no|n\s?°)", 0.8), (r"bc\s*(?:du\s*)?client\b", 0.85), (r"bill\s*to\s*p(?:\.|\s?/)?\s?o\.?\s*(?:no\b\.?|number|#)", 0.9), (r"order\s*ref(?:erence)?\b\.?", 0.7), (r"votre\s*(?:(?:no\b\.?|n\s?°|numero)\s*(?:de\s*)?)?(?:commande|bon)", 0.95), (r"v\s?/\s?(?:commande|c(?:m?de)\b\.?|bon)", 0.9), (r"(?:no|n\s?°|nº|numero)\.?\s*(?:de\s*)?b\.?\s?c\b\.?(?!\s*(?:pst|v\d))", 0.9), (r"b\.\s?c\.(?!\s*(?:pst|v\d))\s*(?:#|no\b\.?|n\s?°)?", 0.8),
    ],
    "invoice_date": [
        (r"invoice\s*date", 1.0), (r"date\s*(?:of\s*)?(?:issue|invoice)", 1.0), (r"issue\s*date", 0.95),
        (r"billing\s*date", 0.95), (r"bill\s*date", 0.9), (r"date\s*de\s*(?:la\s*)?factur(?:e|ation)", 1.0),
        (r"date\s*d'?\s*emission", 0.95), (r"statement\s*date", 0.8), (r"date\s*de\s*la\s*note", 0.8),
        (r"inv\.?\s*date", 0.95), (r"date\s*(?:issued|of\s*issue)", 0.95), (r"(?:(?:bill|invoice)\s*)?issued(?:\s*on)?\b", 0.85), (r"issue\s*date", 0.95),
        (r"credit\s*(?:note|memo)\s*date", 0.95), (r"document\s*date", 0.85), (r"credit\s*date", 0.95), (r"date\s*du\s*credit", 0.9),
        (r"date\s*(?:de\s*)?facture\b", 1.0), (r"dated?\b(?!\s*(?:due|d'?echeance|de\s*commande|d'?expedition|de\s*livraison|du\s*service))", 0.55),
    ],
    "due_date": [
        (r"(?:net\s*)?due\s*date", 1.0), (r"payable\s*le\b", 0.9), (r"date\s*due", 0.95), (r"payment\s*due(?:\s*date)?", 0.9), (r"pay(?:able)?\s*by", 0.8),
        (r"(?:date\s*d'?\s*)?echeance", 1.0), (r"date\s*limite(?:\s*de\s*paiement)?", 0.9), (r"due\s*on\b(?!\s*(?:receipt|demand))", 0.8),
        (r"a\s*payer\s*avant\s*le", 0.85), (r"payer\s*avant", 0.8), (r"please\s*pay\s*by", 0.95),
        (r"payable\s*avant(?:\s*le)?", 0.9), (r"due\b(?!\s*(?:to|from|upon|on\s*receipt))", 0.7),
    ],
    "subtotal": [
        (r"sub\s*-?\s*total", 1.0), (r"sous\s*-?\s*total", 1.0), (r"net\s*amount", 0.9), (r"montant\s*net", 0.9),
        (r"total\s*(?:before|excl\.?|excluding|hors)\s*(?:tax(?:es)?|taxes|(?:gst\s*/\s*)?hst|gst|pst|qst)", 0.95),
        (r"amount\s*before\s*tax", 0.95), (r"montant\s*(?:avant|hors|sans)\s*taxes?", 0.95),
        (r"(?:montant|total)\s*(?:imposable|taxable)", 0.7), (r"s\s*/\s*total", 0.95),
        (r"taxable\s*(?:amount|total)", 0.7),  # below a subtotal on a mixed invoice: the weaker label (B-1539)
        (r"net\s*total", 0.85), (r"total\s*ht\b", 0.9), (r"total\s*(?:avant|sans)\s*taxes?", 0.95),
        (r"total\s*partiel", 0.9), (r"merchandise\s*total", 0.8), (r"line\s*-?\s*items?\s*total", 0.85), (r"total\s*services", 0.5), (r"total\s*sales?\b(?!\s*tax)(?!\s*\(?\s*incl)", 0.8),
        (rf"total\s*(?:of\s*)?(?:fees|charges|services|goods|merchandise|labou?r|materials)\b(?!\s*{_THIS_PERIOD}(?!{_BEFORE_TAX}))", 0.65),
        # A bill's charges of this period, said to be before the tax: "Current charges before taxes" (its total: below).
        (rf"(?:(?:current|new)\s*charges|charges\s*{_THIS_PERIOD}){_BEFORE_TAX}", 0.95),
    ],
    "hst_amount": [(rf"(?:total\s*)?(?:[a-z]{{2}}\s*)?(?:{_A('gst')}\s*/\s*)?{_A('hst')}", 1.0), (rf"(?:{_A('tps')}\s*/\s*)?{_A('tvh')}", 1.0), (r"harmoni[sz]ed\s*sales\s*tax", 1.0), (r"taxe\s*de\s*vente\s*harmonisee", 1.0)],
    "gst_amount": [(rf"(?:total\s*)?(?:federal\s+)?{_A('gst')}(?!\s*/\s*{_A('hst')})", 1.0), (rf"{_A('tps')}(?!\s*/\s*{_A('tvh')})", 1.0), (r"goods\s*and\s*services\s*tax", 1.0),
                   (rf"taxe\s*federale\s*\(?\s*{_A('tps')}\s*\)?", 1.0), (r"taxe\s*sur\s*les\s*produits\s*et\s*(?:les\s*)?services", 1.0)],
    "pst_amount": [(rf"(?:[a-z]{{2}}\s*)?{_A('pst')}", 1.0), (rf"(?:[a-z]{{2}}\s*)?{_A('rst')}", 1.0), (rf"{_A('tvp')}", 1.0), (r"provincial\s*sales\s*tax", 1.0),
                   (r"retail\s*sales\s*tax", 1.0)],
    "qst_amount": [(rf"(?:qc\s+)?{_A('qst')}", 1.0), (rf"{_A('tvq')}", 1.0), (r"quebec\s*sales\s*tax", 1.0),
                   (rf"taxe\s*(?:de\s*vente\s*)?provinciale\s*\(?\s*{_A('tvq')}\s*\)?", 1.0), (r"taxe\s*de\s*vente\s*du\s*quebec", 1.0)],
    "other_charges": [
        (r"(?:freight|shipping|delivery|handling|transport|livraison|frais\s*de\s*(?:livraison|transport|manutention)|"
         r"environmental\s*(?:fee|levy|handling)|eco\s*-?\s*fees?|ecofrais|fuel\s*surcharge|s\s*[/&]\s*h\b)", 0.9),
        (r"(?:volume\s*|promotional\s*|early\s*payment\s*)?discount|escompte|rabais|remise", 0.9),
        # Paid before the invoice: "Posted Pre-Payments (519.35)", "Less deposit", "Deposit applied".
        (r"(?:less\s*:?\s*)?(?:posted\s*)?pre\s*-?\s*payments?(?:\s*(?:applied|received|posted))?|"
         r"(?:less\s*:?\s*)?deposits?\s*(?:applied|received|paid)|less\s*:?\s*deposits?|"
         r"less\s*:?\s*payments?\s*(?:applied|received)", 0.9),
        # The same in French: "Dépôt reçu", "Moins acompte", "Acompte versé", "Moins paiement reçu" (B-2625).
        (r"(?:moins\s*:?\s*)?(?:depots?|acomptes?)\s*(?:recus?|verses?|appliques?|payes?)|moins\s*:?\s*(?:depots?|acomptes?)|"
         r"moins\s*:?\s*(?:paiements?|versements?)\s*(?:recus?|appliques?)", 0.9),
        # The same without "Less": "Payment received", "Paiement reçu", "Acompte", "Deposit" (B-2628).
        (r"payments?\s*received|paiements?\s*recus?|acomptes?|deposits?", 0.85),
        # A credit memo taken off this invoice: "Credit applied", "Less credit memo CM-55", "Crédit appliqué", "Moins note
        # de crédit NC-55" (B-2626).
        (r"(?:less\s*:?\s*)?credits?\s*(?:memo\s*|note\s*)?applied|less\s*:?\s*credit\s*(?:memo|note)?|"
         r"credits?\s*appliques?|moins\s*:?\s*(?:la\s*|le\s*)?(?:(?:note|avis)\s*de\s*)?credit", 0.9),
        # Held back until the work is done: "Less 10% holdback", "Lien holdback this period 10%", "Retenue 10 %".
        (rf"{HELD_BACK}(?:\s*(?:for\s*)?{THIS_PERIOD})?(?:\s*{PCT})?", 0.9),
        # One paid out, or held so far ("Holdback release", "Holdback retained to date"): the total is a person's to check.
        (rf"(?:less\s*:?\s*)?(?:{PCT}\s*)?{HOLDBACK}(?:\s*{PCT})?", 0.9),
    ],
    "tax_total": [
        (r"total\s*(?:sales\s*)?tax(?:es)?\b(?!\s*incl)", 1.0), (r"tax(?:es)?\s*total", 0.95), (r"total\s*des\s*taxes", 1.0),
        (r"taxes\b(?!\s*incl)", 0.6), (r"(?:[a-z]{2,3}\s+)?(?:state\s*|county\s*|city\s*|local\s*)?sales\s*tax\b", 0.85), (r"(?:[a-z]{2,3}\s+)?general\s*excise\s*tax\b", 0.85), (r"tax\s*(?:amount)?\s*$", 0.55), (r"tax\s*:", 0.6), (r"tax\s*[(@]?\s*\d{1,2}(?:[.,]\d{1,3})?\s*%", 0.85),
    ],
    "grand_total": [
        (r"(?:invoice\s*)?total\s*(?:amount\s*)?(?:due|payable)", 1.0), (r"amount\s*due", 0.95), (r"balance\s*due", 0.85),
        (r"total\s*a\s*payer", 1.0), (r"montant\s*(?:total|du|a\s*payer)", 1.0), (r"grand\s*total", 1.0),
        (r"invoice\s*total", 1.0), (r"total\s*de\s*la\s*facture", 1.0), (r"total\s*(?:cad|usd|\$)", 0.95),
        (r"net\s*payable", 0.9), (r"please\s*pay", 0.85), (r"pay\s*this\s*amount", 0.9), (r"somme\s*due\b", 0.95), (r"total\s*(?:amount|invoice)", 0.95),
        # "Please remit 882.00", not "Please remit to:" over an address nor "Please remit payment upon receipt".
        (r"please\s*remit(?:\s*(?:this\s*)?amount)?(?!\s*[a-z/])", 0.85),
        # A bill's or a statement's charges of this period: the invoice's total, not the account's balance due with an
        # earlier one in it ("Previous balance 215.00 | New charges 882.00 | Total amount due 1,097.00"). The solver
        # still takes the total that adds up: "Current charges" before the tax is a subtotal.
        (rf"(?:total\s*)?(?:current|new)\s*charges(?!{_BEFORE_TAX})|total\s*des\s*frais\s*courants|nouveaux\s*frais", 0.95),
        # The same in other words: "Total charges this period", "Charges for this month", "This month's charges".
        (rf"(?:total\s*)?charges\s*{_THIS_PERIOD}(?!{_BEFORE_TAX})", 0.95),
        (rf"(?:total\s*(?:of\s*)?)?this\s*(?:billing\s*)?(?:period|month)\s*['’]?s?\s*charges(?!{_BEFORE_TAX})", 0.95),
        (r"total\s*this\s*invoice", 1.0), (r"net\s*(?:amount|balance)\s*(?:due|payable)", 1.0),
        (r"credit\s*total", 0.9), (r"amount\s*credited", 1.0), (r"total\s*credited", 1.0), (r"montant\s*credite", 1.0), (r"total\s*(?:du\s*)?credit", 0.9), (r"total\b", 0.75),
    ],
    "payment_terms": [
        (r"payment\s*terms", 1.0), (r"terms(?:\s*of\s*payment)?\b", 0.9), (r"conditions\s*(?:de\s*)?(?:paiement|reglement)", 1.0),
        (r"modalites\s*(?:de\s*)?paiement", 1.0), (r"conditions\b", 0.6), (r"termes\b", 0.8),
        (r"modalites(?!\s*(?:(?:de|du)(?![a-z])|d\s*'))", 0.8),  # "Modalités : Net 30", not "Modalités de livraison"
    ],
}  # fmt: skip

# "Total Exclusive", "Total (excl. tax)", "Total (before GST/HST)": of tax, not "Total (excluding holdback)".
_TOTAL_EXCLUSIVE = (r"total\s*(?:exclusive\b(?!\s*of\b(?!\s*(?:sales\s*)?(?:tax|[ghpqr]st\b)))|"
                    r"\(\s*(?:excl\b\.?|excluding|before)\s*(?:sales\s*)?(?:tax(?:es)?|[ghpqr]st(?:\s*/\s*[ghpq]st)?)\s*\))")  # fmt: skip

# Labels whose value is NOT the field: a reading next to one of these loses the field's label match.
DISTRACTORS: dict[str, list[str]] = {
    "invoice_date": [r"order\s*date", r"p(?:\.|\s?/)?\s?o\.?\s*date", r"purchase\s*order\s*date", r"date\s*(?:shipped|ordered|delivered|received|paid|printed)",
                     r"date\s*(?:out|in|rented|returned)\b", r"last\s*payment\s*date",  # a rental's, a bill's
                     r"date\s*of\s*(?:order|shipment|delivery|service|supply)", r"invoice\s*period", r"billing\s*period", r"ship(?:ping|ment)?\s*date", r"due\s*date", r"date\s*due", r"delivery\s*date",
                     r"date\s*de\s*commande", r"date\s*d'?\s*exigibilite", r"date\s*d'?\s*expedition", r"date\s*de\s*livraison", r"echeance",
                     r"service\s*(?:date|period)", r"period", r"periode", r"date\s*limite", r"payment\s*due",
                     r"date\s*de\s*la\s*commande", r"quote\s*date", r"date\s*de\s*soumission", r"printed", r"imprime",
                     # The French "date printed / received / of service / paid", a period's start or end (B-2536).
                     r"date\s*(?:de\s*|d\s*['’]?\s*)(?:impression|reception|service|paiement|debut|fin|effet)\b",
                     # The day of the order, the delivery, the work or the rental ("Date Out", "Date Entered", "Date du bon").
                     r"date\s*(?:last|out|in|off|on\s*rent|entered|needed|requested|promised|wanted|booked|opened|closed|completed|started|returned|quoted|scheduled|of\s*(?:work|job|rental|return))\b",
                     r"date\s*(?:de\s*|du\s*|des\s*|d\s*['’]?\s*)?(?:bon|commande|travaux|location|retour|livraison|expedition|entree|sortie|requise|promise|soumission|ramassage|chantier|contrat)\b",
                     r"date\s*recue?s?\b", r"date\s*(?:required|of\s*(?:last\s*payment|birth|loss))\b"],
    "invoice_number": [r"inv\s?-\s?\d",  # "INV -4471": OCR's space in the number "INV-4471", not a label
                       r"invoice\s*date", r"invoice\s*total", r"invoice\s*amount", r"customer\s*(?:no|#|number|id)",
                       r"account\s*(?:no|#|number|:)", r"no\s*de\s*client", r"no\s*de\s*compte", r"client\s*(?:no|#)",
                       r"quote", r"soumission", r"order", r"commande", r"p(?:\.|\s?/\s?)?o\.?\b", r"phone", r"tel", r"fax",
                       r"date",
                       # A credit note's reference to the invoice it credits is not its own number.
                       r"facture\s*(?:originale|d'?\s*origine)", r"original\s*invoice", r"applies\s*to", r"against\s*invoice",
                       # The customer's own reference: "Réf. client", "Ref. Customer".
                       r"ref(?:erence)?\.?\s*(?:du\s*)?(?:client|customer)",
                       r"re(?:f\.?|:)?\s*invoice", r"ref\.?\s*(?:de\s*(?:la\s*)?)?facture"],
    "po_number": [r"po\s?-\s?\d", r"p(?:\.|\s?/)?\s?o\.?\s*box", r"p(?:\.|\s?/)?\s?o\.?\s*date", r"date\s*(?:du\s*)?(?:b\.?\s?c\.?|bon)", r"our\s*(?:order|ref)", r"notre\s*(?:commande|reference)", r"packing\s*slip", r"bon\s*de\s*livraison", r"c\.?\s?p\.?\s*\d", r"case\s*postale", r"sales\s*order", r"order\s*date",
                  r"date\s*de\s*commande"],
    "grand_total": [r"sub\s*-?\s*total", r"sous\s*-?\s*total", r"total\s*(?:tax|taxes|des\s*taxes)(?![a-z])(?!\s*incl)", r"previous",
                    rf"total\s*(?:{_A('gst')}|{_A('hst')}|{_A('pst')}|{_A('qst')}|{_A('tps')}|{_A('tvh')}|{_A('tvq')})(?!\s*(?:incl|inclus))",
                    r"solde\s*(?:precedent|anterieur|reporte)", r"payments?\s*(?:received|recu)", r"paiements?\s*recus?",
                    r"(?:total\s*)?balance\s*(?:forward|brought\s*forward)", r"(?:total\s*)?(?:overdue|past\s*due)\s*(?:balance|amount)",
                    r"total\s*(?:des\s*)?(?:qty|quantity|quantite|items|articles|hours|heures|weight|poids)", r"discount",
                    r"escompte", r"remise", r"credit\s*applied", r"total\s*ht\b", r"total\s*(?:before|avant|hors|excl)",
                    _TOTAL_EXCLUSIVE, r"net\s*total", r"total\s*partiel",
                    rf"total\s*(?:of\s*)?(?:fees|charges|services|goods|merchandise|labou?r|materials)\b(?!\s*{_THIS_PERIOD}(?!{_BEFORE_TAX}))"],
    "subtotal": [],
    "tax_total": [r"tax\s*(?:id|reg|registration|no|number|#)", r"taxable", r"taxe?s?\s*incl", r"before\s*tax",
                  r"avant\s*taxes", r"hors\s*taxes", r"excl", r"exempt"],
}  # fmt: skip

_REG_WORDS = re.compile(r"\b(reg|registration|regist|no|number|num|#|n\s?°|nº|inscription|bn|business)\b|#", re.I)

_SPLIT_BN = re.compile(r"\d{3,}[\d\s.-]*\s*R\s*[TP]\b", re.I)

_PERCENT = re.compile(
    r"\d+(?:[.,]\d+)?\.?\s*%|@\s*\d{1,2}(?:[.,]\d{1,3})?\s*[%8]?(?![\d.,])|[(（]\s*\d{1,2}(?:\s*%|8|[.,]\d{1,3}\s*%|[.,]\d{3}8)\s*[)）]"
)  # 13%, @ 13%, (13%), OCR's "@138" / "(138)" / "（9,9758）", and a speck read as a period before the sign ("9,975.%")


@dataclass
class _LabelHit:
    field: str
    line: Line
    strength: float
    end: int  # character offset in the line text where the value may start
    label_text: str
    start: int = 0  # where the label's box starts: a label after another label on the line starts there
    weak: bool = False  # one of ``WEAK_LABELS``
    fallback: bool = False  # read only when no other label for its field is on the document
    unmeasured: bool = False  # found by a rule the benchmark never exercises: its reading is marked ``UNMEASURED``
    credit_only: bool = False  # one of ``CREDIT_ONLY_LABELS``: read only on a document that calls itself a credit


# Labels seen on real invoices (sweep 4): an English variant, and the German, Dutch, Italian, Spanish and French
# (France) words for the totals, the invoice's number and its dates. Tried after the labels above. (Plain text:
# accents off, "fällig" is "fallig".)
_RATE_FIRST = r"\d{1,2}(?:[.,]\d{1,3})?\s*%\s*"  # a receipt's "13%HST", "15.00%HST:", "5% GST"

MORE_LABELS: dict[str, list[tuple[str, float]]] = {
    "hst_amount": [(rf"{_RATE_FIRST}(?:{_A('hst')}|{_A('tvh')})", 0.95)],
    "gst_amount": [(rf"{_RATE_FIRST}(?:{_A('gst')}|{_A('tps')})(?!\s*/\s*(?:hst|tvh))", 0.95)],
    "pst_amount": [(rf"{_RATE_FIRST}(?:{_A('pst')}|{_A('rst')}|{_A('tvp')})", 0.95)],
    "qst_amount": [(rf"{_RATE_FIRST}(?:{_A('qst')}|{_A('tvq')})", 0.95)],
    "invoice_number": [
        (r"rechnungs\s*-?\s*(?:nummer|nr\b\.?)", 1.0), (r"factuur\s*-?\s*(?:nummer|nr\b\.?)", 1.0),
        (r"(?:numero|n\.?)\s*(?:de\s*)?factura|factura\s*(?:n\s?[°ºo]\.?|numero)", 0.95),
        (r"fattura\s*(?:n\s?[°ºo]\.?|numero)|numero\s*(?:di\s*)?fattura", 0.95), (r"beleg\s*-?\s*(?:nummer|nr\b\.?)", 0.8),
        # The title with its number: "Rechnung Nr. 42", "Handelsrechnung (380) Nr. 471102 vom ...", "Rechnung # RE-1/499".
        (r"(?:[a-z]*rechnung(?:skorrektur)?|gutschrift|factuur)\s*(?:\(\d{3}\)\s*)?(?:nr\b\.?|#|nummer)", 0.9),
        # A French credit note's title with its number ("Avoir AV-2017-0005", "Avoir n° 12"), as "Note de crédit 051527-CR".
        (r"(?:no|n\s?°|nº|numero)\.?\s*(?:de\s*)?(?:l'?\s*)?avoir|avoir(?=\s*[:#]?\s*(?:n\s?[°º]\.?\s*)?[a-z]{0,4}-?\d)", 0.6),
        (rf"(?:cash|tax|sales|commercial)\s*inv(?:oice)?\.?\s*{_NO}", 0.95),  # "Cash Inv No.: 7803F712", "Tax Invoice No."
    ],
    "invoice_date": [
        (r"rechnungsdatum", 1.0), (r"factuur\s*datum", 1.0), (r"data\s*(?:della\s*)?fattura", 0.95),
        (r"fecha\s*(?:de\s*(?:la\s*)?)?(?:factura|emision)", 0.95), (r"beleg\s*-?\s*datum", 0.8), (r"datum\b", 0.55),
        (r"data\s*(?:da|de)\s*emissao", 0.95),
    ],
    "due_date": [
        (r"fallig(?:keit|keitsdatum)?(?:\s*am)?\b", 0.9), (r"zahlbar\s*bis", 0.9), (r"vervaldatum", 1.0),
        (r"(?:data\s*di\s*)?scadenza", 0.9), (r"(?:fecha\s*de\s*)?vencimiento", 0.9),
    ],
    "subtotal": [
        (r"(?:invoice|order)\s*sub\s*-?\s*total", 1.0), (r"rechnungssumme\s*(?:netto|ohne\s*u\.?\s?st|exkl|excl)", 0.9),
        (r"netto\s*-?\s*summe|summe\s*netto|zwischensumme|gesamt\s*netto|netto\s*gesamt|nettobetrag\s*gesamt", 0.95),
        (r"netto\b", 0.6), (r"subtotaal", 1.0), (r"totaal\s*excl\b\.?(?:\s*btw)?", 0.95), (r"(?:totale\s*)?imponibile", 0.9),
        (r"base\s*imponible", 0.9), (r"montant\s*h\.?\s?t\b\.?", 0.9), (r"total\s*h\.?\s?t\b\.?", 0.9),
        (r"net\s*worth", 0.85), (r"positionssumme|summe\s*(?:der\s*)?positionen", 1.0),
        (r"(?:totaal\s*)?excl(?:\.|usief)?\s*btw", 0.95),
    ],
    "other_charges": [
        (r"(?:gesamtbetrag\s*der\s*)?zuschlage?\b", 0.85), (r"(?:gesamtbetrag\s*der\s*)?abschlage?\b|rabatt\b", 0.85),
        (r"(?:zzgl\.?|zuzuglich)\s*(?:versand|fracht|porto|verpackung)\w*|versandkosten|frachtkosten", 0.85),
        (r"(?:abzgl\.?|abzuglich)\s*\w+|sondernachlass|nachlass\b", 0.85),
    ],
    "tax_total": [
        (r"(?:summe\s*)?(?:mwst|mehrwertsteuer|umsatzsteuer(?!\s*-?\s*(?:aufschl|id))|u\.?\s?st\b\.?(?!\s*[.-]?\s*(?:id|nr)))", 0.85),
        (r"steuerbetrag", 0.8), (r"steuerbasisbetrag", 0.7),
        (r"(?:zzgl\.?|zuzuglich)\s*(?:umsatzsteuer|mehrwertsteuer|mwst|u\.?\s?st\b)", 0.85), (r"btw\b(?!\s*-?\s*(?:nr|nummer|id))", 0.85), (r"iva\b", 0.7), (r"imposta(?:\s*iva)?", 0.9),
        (r"(?:total\s*|montant\s*)?t\.?v\.?a\b\.?(?!\s*intra)", 0.85), (r"(?:total\s*)?vat\b(?:\s*amount)?", 0.85),
    ],
    "grand_total": [
        (r"rechnungssumme\s*(?:brutto|inkl)", 1.0),
        (r"brutto\s*-?\s*summe|summe\s*brutto|bruttobetrag|gesamt\s*brutto|brutto\s*gesamt", 1.0),
        (r"gesamtbetrag(?!\s*der\s*(?:zu|ab)schl)|gesamtsumme|rechnungsbetrag|zahlbetrag|endbetrag", 0.95),
        (r"zu\s*zahlen(?:der\s*betrag)?", 0.9), (r"brutto\b", 0.75),
        (r"totaal(?:\s*(?:incl\b\.?(?:\s*btw)?|bedrag|te\s*betalen))?", 0.9), (r"te\s*betalen", 0.9),
        (r"totale(?:\s*(?:documento|fattura|da\s*pagare))?", 0.9), (r"total\s*a\s*pagar|importe\s*total", 1.0),
        (r"total\s*t\.?\s?t\.?\s?c\b\.?|montant\s*t\.?\s?t\.?\s?c\b\.?|net\s*a\s*payer", 1.0),
        (r"gross\s*(?:worth|total|amount)", 0.9),
    ],
}  # fmt: skip

for _field, _pats in MORE_LABELS.items():
    LABELS[_field] = [*LABELS[_field], *_pats]

# A progress billing's labels: the work billed this period, before the holdback or less it, the amount due for it, and
# a tax added ("Add GST 5%").
BILLING_LABELS: dict[str, list[tuple[str, float]]] = {
    "subtotal": [
        (rf"(?:total|gross)\s*(?:amount|value|work|progress)?\s*(?:completed|performed|billed|claimed)?\s*{THIS_PERIOD}", 0.9),
        (r"gross\s*(?:billing|claim|progress)\b", 0.9), (r"current\s*work\b", 0.8), (WORK_THIS_PERIOD, 0.85),
        (rf"net\s*(?:billing|claim|before\s*tax(?:es)?|{THIS_PERIOD})\b", 0.9), (r"current\s*amount\s*before\s*tax(?:es)?", 0.95),
        (rf"(?:amount|total)\s*(?:less|net\s*of|after)\s*{HOLDBACK}", 0.9),
    ],
    "grand_total": [
        (rf"(?:(?:current|net|total)\s*)*(?:payment|amount|balance)?\s*(?:due|payable)\s*(?:for\s*)?{THIS_PERIOD}", 1.0),
        (r"current\s*(?:payment|amount|balance)\s*(?:due|payable)", 1.0), (r"amount\s*payable", 0.95),
        (r"total\s*(?:including|incl\.?|with)\s*tax(?:es)?", 0.95),
    ],
    **{f"{tax}_amount": [(rf"(?:add|plus)\s*:?\s*(?:{_RATE_FIRST})?(?:{'|'.join(_A(name) for name in names)})", 0.95)]
       for tax, names in (("hst", ("hst", "tvh")), ("gst", ("gst", "tps")), ("pst", ("pst", "rst", "tvp")), ("qst", ("qst", "tvq")))},
}  # fmt: skip

for _field, _pats in BILLING_LABELS.items():
    LABELS[_field] = [*LABELS[_field], *_pats]

BILLED_WORK = re.compile("|".join(f"(?:{rx})" for rx, _s in BILLING_LABELS["subtotal"]))

# Weak labels (sweep 4): words that name the invoice's number or date on some documents and something else on others.
# A value read after one is its own evidence pattern ("weak-label-..."): never verified or likely on a real label's
# measured record. A fallback one (``True``) is read only when no other label for the field is on the document: on a
# Canadian invoice "Receipt Date" is the day the goods came in, "Receipt No." a payment's receipt.
WEAK_LABELS: dict[str, list[tuple[str, float, bool]]] = {
    "invoice_number": [
        (r"nr\b\.?(?=\s*:?\s*[a-z]{0,3}-?\d)", 0.35, False),  # "Nr. 471102" beside its title, as "No. 4471"
        # A receipt's or a hotel bill's own number: "Receipt Number 334567", "Receipt # No.: 9876", "Folio Number: 12345".
        (rf"receipt\s*(?:{_NO}|id\b)", 0.8, True), (rf"folio\s*{_NO}", 0.7, True),
        (r"factuur\b(?!\s*(?:datum|adres|totaal|bedrag|nummer))", 0.45, False),
        (r"numero\s*$", 0.45, False),  # a header's cell: "Numéro" over the number
        (r"numero\s*:(?!\s*\(?\d{3}\)?[\s.-]*\d{3}[\s.-]*\d{4})", 0.45, False),  # "NUMERO: ABC12345", not a phone
    ],
    "invoice_date": [(r"receipt\s*date", 0.9, True), (r"fecha\b", 0.55, False)],
}  # fmt: skip

for _field, _weak in WEAK_LABELS.items():
    LABELS[_field] = [*LABELS[_field], *((rx, st) for rx, st, _fb in _weak)]

# A credit memo's number under a short label: "Memo No: CN-0913" under its "CREDIT MEMO" title. Read only on a document
# that calls itself a credit (``credit_titled``): an invoice's "Memo" is a note, not its number. Never printed by the
# benchmark (``UNMEASURED_LABELS``).
# ("No de crédit": the same.)
CREDIT_ONLY_LABELS: dict[str, list[str]] = {
    "invoice_number": [rf"memo\s*{_NO}", r"(?:no|n\s?°|nº|numero)\.?\s*(?:de\s*|du\s*)?credit\b"]
}

# The supplier's words for its own invoice. On a credit note they name the invoice it credits ("Our Invoice No. 48213"
# beside "No. 77120"), never the credit's own number: not read there.
OWN_INVOICE_LABELS = [
    rf"our\s*inv(?:oice|\.)?\s*(?:{_NO})?",
    rf"notre\s*(?:(?:no\b\.?|n\s?°|numero)\s*(?:de\s*)?)?facture\s*(?:{_NO})?",
    rf"(?:rental|service|progress|freight|repair|parts|final)\s*invoice\s*{_NO}",
]
NOT_ON_A_CREDIT = re.compile(
    r"(?:our\s*inv|notre\s.*facture|(?:rental|service|progress|freight|repair|parts|final)\s*invoice|"
    r"facture\s*de\s*(?:location|service|transport))"
)

# Labels for the terms, the PO, the due date and the totals seen on real invoices that the benchmark never prints: a
# value read by one is marked ``UNMEASURED`` (a person checks it). Tried after all the labels above.
UNMEASURED_LABELS: dict[str, list[tuple[str, float]]] = {
    # The supplier's own words for it: "Our Invoice No.", "Notre facture", "Rental Invoice # 4471", "Doc. No.",
    # "No. document". A kind of invoice that may also be another company's, passed on ("Freight Invoice #"), gives way
    # to "Invoice No.".
    "invoice_number": [
        *((rx, 0.9) for rx in CREDIT_ONLY_LABELS["invoice_number"]), (rf"c\.?\s?m\.?\s*{_NO}", 0.9),
        *((rx, 0.9) for rx in OWN_INVOICE_LABELS[:2]), (OWN_INVOICE_LABELS[2], 0.44), (rf"credit\s*invoice\s*{_NO}", 0.95),
        # The title with its number and no "No.": "RENTAL INVOICE 75122-04" (four characters or more, not "Progress Invoice 12").
        (r"(?:rental|service|progress|freight|repair|parts)\s*invoice(?=\s*:?\s*[a-z]{0,4}-?\d[\w/-]{3})", 0.44),
        (rf"doc\.?\s*{_NO}", 0.6), (r"(?:no\b\.?|n\s?°|nº|numero)\s*(?:de\s*|du\s*)?document\b", 0.6),
    ],
    # "Invoiced On", "Doc. Date", "Facturé le", "Émise le"; not "Invoiced Through" (the end of the period billed).
    "invoice_date": [
        (r"doc\.?\s*date", 0.85), (r"(?:facturee?|emise?)\s*le\b", 0.9),
        (r"invoiced(?:\s*on)?\b(?!\s*(?:to|by|amount|total|for|through|thru|up|until|till|since|from)\b)", 0.85),
    ],
    "payment_terms": [
        (r"condicion(?:es)?\s*de\s*pago", 0.9), (r"(?:termini|condizioni)\s*(?:di\s*)?pagamento", 0.9),
        (r"zahlungs\s*-?\s*(?:bedingungen|konditionen|ziel)", 0.85), (r"betalings\s*-?\s*(?:voorwaarden|termijn|conditie)s?", 0.85),
    ],
    # German: the customer's order ("Bestellung: B123456789", "Bestell-Nr"), not its date ("Bestellung vom 01.03.").
    "po_number": [
        (r"(?:ihre\s*)?bestellung(?:\s*(?:nr\b\.?|nummer))?(?!\s*vom)", 0.85), (r"(?:ihre\s*)?bestell\s*-?\s*(?:nr\b\.?|nummer)", 0.85),
        # A Quebec supplier's short forms: "Votre no de commande", "V/Commande", "B/C", "No B/C".
        (r"votre\s*(?:no\b\.?|n\s?°|numero)\s*(?:de\s*)?(?:commande|b\s?/\s?c)|v\s*/\s*(?:commande|b\s?/\s?c)", 0.9),
        (r"(?:(?:no\b\.?|n\s?°|numero)\s*(?:de\s*)?)?(?:b\s?/\s?c\b|bc\s*no\b\.?)", 0.85),
    ],
    # "Invoice Due Date" (a grid's heading), Canada Post's "Your payment is due by", Amazon's "TOTAL AMOUNT DUE ON
    # August 3, 2014", Dutch and German labels ("Zahlungsziel" may be the terms instead: only a date is read).
    "due_date": [
        (r"invoice\s*due\s*date", 0.95), (r"(?:your\s*)?payment\s*is\s*due\s*(?:by|on)\b", 0.9),
        (r"(?:total\s*)?(?:amount|balance)\s*due\s*(?:on|by)\b(?![^|]*(?:deliver|account|as\s*of|discount|after|livraison))", 0.85), (r"vervaldag", 0.95), (r"falligkeitstag", 0.9),
        (r"zahlungsziel", 0.8),
        (r"date\s*d'?\s*exigibilite", 0.95), (r"(?:exigible|payable|du)\s*le\b", 0.85), (r"date\s*de\s*paiement\s*due?\b", 0.9),
    ],
    # An accounting package's "Total Exclusive" over its "Total GST", and "Total (excl. tax)" (B-3909).
    "subtotal": [(_TOTAL_EXCLUSIVE, 0.95)],
    # "Amount Payable", "Balance owing", "Solde à payer": below a bare "Total", which is the invoice's before a deposit
    # (B-3908); "Owing" alone, under "Paid" (B-3995).
    "grand_total": [(r"(?:amount|balance)\s*(?:payable|owing)|solde\s*(?:a\s*payer|du\b(?!\s*[a-z]))", 0.7),
                    (r"owing\b(?!\s*[a-z])", 0.7)],
}  # fmt: skip

for _field, _pats in UNMEASURED_LABELS.items():
    LABELS[_field] = [*LABELS[_field], *_pats]

_UNMEASURED_LABEL = {f: re.compile("|".join(f"(?:{rx})" for rx, _s in pats)) for f, pats in UNMEASURED_LABELS.items()}

DISTRACTORS["tax_total"] += [r"btw\s*[a-z]{2}\s*\d", r"btw\s*prijs", r"u\.?\s?st\.?\s*[.-]?\s*id", r"btw\s*-?\s*(?:nr|nummer|id)", r"tva\s*intra",
                             r"(?:n\s?[°º]|no\b\.?|numero)\s*(?:de\s*)?tva", r"vat\s*(?:no\b|reg|number|id\b|#)"]  # fmt: skip

DISTRACTORS["grand_total"] += [r"totaal\s*excl", r"totale\s*imponibile"]

# The contract's, the work's to date or the work's before the tax, on a progress billing: not what it bills ("Total
# contract value", "Total completed and stored to date", "Total earned less retainage", "Gross amount this claim").
# Dropped where another total is printed, not where it is the only one, under the tax ("GST | Total due to date":
# ``entry._claim_totals``).
NOT_BILLED = re.compile(
    rf"total\s*(?:(?:original|revised|adjusted|current)\s*)?(?:sub\s*-?\s*)?contract|total\s*(?:[a-z&]+\s+){{0,4}}to\s*date"
    rf"|total\s*(?:earned|previous)|(?:gross|total)\s*(?:amount|value|work|progress)\s*{THIS_PERIOD}|gross\s*{THIS_PERIOD}"
)

# "TOTAL HST INCL." is the total with the tax in it, not the tax.
for _field in ("hst_amount", "gst_amount"):
    DISTRACTORS.setdefault(_field, []).append(
        r"total\s*(?:[a-z]{2}\s*)?(?:gst\s*/\s*)?(?:hst|gst)\.?\s*(?:incl|inclus)"
    )

DISTRACTORS["invoice_number"] += [r"invoice\s*sub\s*-?\s*total",  # "Invoice Subtotal 1020.58" is no invoice number
                                  # A credit note's "Facture liée FA-2017-0010" / "Ursprungsbeleg-Nr": the invoice it credits.
                                  r"facture\s*(?:liee|associee|initiale|concernee|corrigee|de\s*reference)",
                                  r"(?:ursprungs|bezugs)\s*(?:rechnung|beleg)"]  # fmt: skip


@functools.cache
def _label_rx(rx: str) -> re.Pattern[str]:
    # A label ends where letters end, even when OCR glued it to its value ("Dated25/05/2025", "No.033"):
    # every word boundary in the table means "no letter follows".
    return re.compile(rx.replace(r"\b", r"(?![a-z])"))


def _compile() -> dict[str, list[tuple[re.Pattern[str], float]]]:
    return {f: [(_label_rx(rx), s) for rx, s in pats] for f, pats in LABELS.items()}


_LABELS = _compile()

_WEAK = {_label_rx(rx) for weak in WEAK_LABELS.values() for rx, _s, _fb in weak}

_FALLBACK = {_label_rx(rx) for weak in WEAK_LABELS.values() for rx, _s, fb in weak if fb}

_CREDIT_ONLY = {_label_rx(rx) for rxs in CREDIT_ONLY_LABELS.values() for rx in rxs}

_DISTRACT = {f: [re.compile(rx) for rx in pats] for f, pats in DISTRACTORS.items()}

_OCR_LABEL_GAP = re.compile(r"(?<=[a-z]{2})[.·_-](?=[a-z]{2})")

_OCR_LABEL_ONE = re.compile(r"(?<=[a-z]{3})1(?![\d.,])")  # a 1 OCR read for the l ending a word: "tota1", "subtota1"

_OCR_LABEL_ZERO = re.compile(r"(?<=[a-z]{2})0(?=[a-z]{2})")  # a 0 OCR read for the o inside a word: "inv0ice"

_OCR_WORD_SPECK = re.compile(r"(?<=[a-z]{2})[.·]\s+(?=[a-z]{2})")

_NEXT_WORD = re.compile(r"\s+(?=[a-z])")

_GLUED_NUMBER = re.compile(r"[A-Z]{1,4}[-/]?\d")

_PAGE_NUMBER = re.compile(r"(?:page|seite|pagina)\s*[\dl]{1,3}\s*(?:/|of|de|sur|von)\s*\d{1,3}\s+(?=[a-z])")

_QST_OR_PST = re.compile(r"\s*(?:q\.?s\.?t|t\.?v\.?q)\.?\s*/\s*(?:p\.?s\.?t|t\.?v\.?p)(?![a-z])")  # "QST/PST"

_PST_OR_QST = re.compile(rf"\s*/\s*(?:{_A('qst')}|{_A('tvq')})")

# A province's own tax, dotted or not: a GST label's line that names one too ("GST/PST 22.00", "TPS et TVQ") may print
# one amount for the two (``entry._two_taxes_together``, D-437).
_PROVINCE_TAX_NAMED = re.compile(rf"(?<![a-z])(?:{_A('pst')}|{_A('rst')}|{_A('qst')}|{_A('tvp')}|{_A('tvq')})")

# The supplier's QST or PST registration number, as printed beside its label: the province's tax it charges.
_QST_REG = re.compile(
    r"(?<![a-z])(?:q\.?s\.?t|t\.?v\.?q)(?![a-z])[\s.:#]*(?:(?:no|n°|reg|registration)\.?[\s:#]*)?\d{10}"
)

_PST_REG = re.compile(r"(?<![a-z])(?:p\.?s\.?t|r\.?s\.?t|t\.?v\.?p)(?![a-z])[\s.:#-]*(?:(?:no|n°|reg|registration)\.?[\s:#]*)?"
                      r"(?:pst-?)?\d[\d-]{5,12}\d(?![\d.,%])")  # fmt: skip


# "Commande émise le", "Soumission 881 émise le": the order's or the quote's date, not the invoice's (B-4171).
_ORDERS = re.compile(r"(?<![a-z])(?:commande|soumission|devis|contrat|permis|bon)(?![a-z])(?!.*facture)")


def _hits_at(line: Line, text: str, starts: list[int], chained: set[int] | None = None) -> list[_LabelHit]:
    hits: list[_LabelHit] = []
    for field, pats in _LABELS.items():
        for rx, strength in pats:
            for st in starts:
                m = rx.match(text, st)
                if not m or m.end() == st:
                    continue
                # A label must end on a word boundary (avoids "Totalement", "Dated").
                # (A label glued to a number is fine: OCR drops spaces, "GST5%", "Net30".)
                if m.end() < len(text) and text[m.end() - 1].isalpha() and text[m.end()].isalpha():
                    # Unless OCR glued a title to its number: "AvoirAV-2017-0005" (lower case, then the number's
                    # capitals and a digit).
                    glued = field in ("invoice_number", "po_number") and line.text[m.end() - 1 : m.end()].islower()
                    if not (glued and _GLUED_NUMBER.match(line.text, m.end())):
                        continue
                end = m.end()
                # "Invoice No. / No facture: 123": the value follows the second (translated) label.
                for _ in range(2):
                    sep = re.match(r"\s*[/-]\s*", text[end:])
                    if not sep:
                        break
                    nxt = next(
                        (
                            m2
                            for rx2, _s in pats
                            if (m2 := rx2.match(text, end + sep.end())) and m2.end() > end + sep.end()
                        ),
                        None,
                    )
                    if nxt is None:
                        break
                    end = nxt.end()
                label_text = text[st:end]
                box_start = st if chained and st in chained else 0
                if _distracted(field, text[st:]) or (
                        field == "invoice_date" and text.startswith("emis", st) and _ORDERS.search(text[:st])):  # fmt: skip
                    continue
                both = _PST_OR_QST.match(text, end) if field == "pst_amount" else None
                if field == "hst_amount" and "/" in label_text:
                    for hit_field in _combined_tax_fields(text):
                        hits.append(_LabelHit(hit_field, line, strength, end, label_text, box_start))
                elif both:  # "PST/QST", "TVP/TVQ": one column for whichever the province charges
                    end = both.end()
                    for hit_field in ("pst_amount", "qst_amount"):
                        hits.append(_LabelHit(hit_field, line, strength, end, text[st:end], box_start))
                else:
                    hits.append(_LabelHit(field, line, strength, end, label_text, box_start, rx in _WEAK,
                                          rx in _FALLBACK, credit_only=rx in _CREDIT_ONLY))  # fmt: skip
                break
            else:
                continue
            break
    return hits


def _combined_tax_fields(text: str) -> tuple[str, ...]:
    """A "GST/HST" label holds GST at 5% and HST at 13-15%. The printed rate tells which; without one
    both are proposed and the totals solver picks the one whose rate fits the subtotal."""
    m = _PERCENT.search(text)
    if m:
        num = re.search(r"\d+(?:[.,]\d+)?", m.group(0)).group(0)
        if "%" not in m.group(0) and num in ("58", "138", "148", "158"):
            num = num[:-1]  # OCR's "8" for the percent sign: "@58" / "(138)" for 5% / 13%
        rate = float(num.replace(",", "."))
        return ("gst_amount",) if abs(rate - 5.0) < 0.01 else ("hst_amount",)
    return ("hst_amount", "gst_amount")


def _distracted(field: str, text_from_label: str) -> bool:
    text_from_label = _OCR_WORD_SPECK.sub(" ", text_from_label)  # OCR's "Date. limite de paiement"
    for rx in _DISTRACT.get(field, []):
        if rx.match(text_from_label):
            return True
    return False
