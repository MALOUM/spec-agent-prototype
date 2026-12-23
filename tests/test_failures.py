from spec_agent import failures
from spec_agent.repo import RepoError


class EndpointConnectionError(Exception):
    """Même nom que l'exception de botocore : `explain` reconnaît la classe par son nom."""


def test_une_erreur_de_depot_garde_son_message():
    told = failures.explain(RepoError("GitHub a répondu 404 pour a/b. Repo introuvable."))
    assert told["message"] == "GitHub a répondu 404 pour a/b. Repo introuvable."
    assert told["type"] == "RepoError"


def test_une_panne_du_stockage_est_dite_en_clair_avec_un_conseil():
    told = failures.explain(EndpointConnectionError('Could not connect to the endpoint URL: "http://s3:9000/x"'))
    assert told["message"] == "Le stockage S3 n'a pas répondu."
    assert "relancez" in told["hint"]
    assert "Could not connect" in told["detail"]


def test_la_cause_d_origine_est_retrouvee_sous_une_erreur_generique():
    try:
        try:
            raise EndpointConnectionError("s3 absent")
        except EndpointConnectionError as exc:
            raise RuntimeError("la tâche a échoué") from exc
    except RuntimeError as wrapped:
        assert failures.explain(wrapped)["message"] == "Le stockage S3 n'a pas répondu."


def test_une_erreur_inconnue_reste_lisible_et_bornee():
    told = failures.explain(ValueError("x" * 5000))
    assert len(told["message"]) == failures.MAX_MESSAGE_CHARS and told["hint"] == ""


def test_l_ecriture_de_la_cause_ne_masque_jamais_l_erreur(monkeypatch):
    saved = {}

    class FakeStorage:
        def __init__(self, settings):
            pass

        def put_json(self, key, body):
            saved[key] = body

    monkeypatch.setattr(failures, "Storage", FakeStorage)
    monkeypatch.setattr(failures, "load_settings", lambda: None)
    try:
        with failures.reported("20260101-000000-abcdef", "plan"):
            raise RepoError("Archive refusée")
    except RepoError:
        pass
    (key, body), = saved.items()
    assert key.endswith("20260101-000000-abcdef/error.json")
    assert body["step"] == "plan" and body["message"] == "Archive refusée"

    def broken(settings):
        raise OSError("stockage absent")

    monkeypatch.setattr(failures, "Storage", broken)
    failures.record("20260101-000000-abcdef", "plan", ValueError("x"))  # ne lève pas
    assert failures.error_key("r", "abc").endswith("/errors/abc.json")
