"""Classificazione fiume | lago_diga dal nome (base.classifica_stazione).

Nomi veri delle tre regioni: le lago/diga leggono quote d'invaso (es.
Ridracoli 530-547 m s.l.m.), incompatibili con soglie di piena e banda
storica dei fiumi. I falsi positivi (toponimi che contengono "lago"
ma misurano un canale: Torre del Lago, Pontelagoscuro) devono restare
fiumi.
"""
import pytest

from connectors.base import classifica_stazione


@pytest.mark.parametrize("nome", [
    # dighe e invasi veri, nomi espliciti
    "Diga di Ridracoli",
    "Molato Diga Monte",
    "Mignano Diga",
    "Conca Diga",
    "Invaso",
    "Suviana",                      # nome pulito ma e' l'invaso (66-70 m)
    "Lago di Garda a Peschiera Navigarda",
    "Diga",
    # casse di espansione: bacini gestiti, non idrologia del fiume
    "Cassa Crostolo SIAP",
    "Casse Espansione Enza monte",
    "Casse Espansione Enza SIAP",
    "Parma cassa invaso CAE",
    "Rubiera casse valle",
    "Cassa di espansione del fiume Gua' a Ponte Asse",
    "Cassa Piaggioni Invaso",
    "Guappero cassa monte",
    "Ponte alle Vanne Cassa",
])
def test_lago_diga(nome):
    assert classifica_stazione(nome) == "lago_diga"


@pytest.mark.parametrize("nome", [
    "Torre del Lago",               # canale emissario, non il lago
    "Pontelagoscuro",               # "lago" dentro il toponimo
    "Pontelagoscuro idrometro Boicelli",
    "Pievepelago idro",             # Appennino: pieve-lago
    "Po a Cavanella Po",            # fiume alla foce (soglia al medio mare)
    "Adige a Boara Pisani",
    "Bacchiglione a Vicenza",
    "Cordevole a Saviner",
])
def test_fiume(nome):
    assert classifica_stazione(nome) == "fiume"
