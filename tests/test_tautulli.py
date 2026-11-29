import httpx

from recommender.clients.tautulli import Tautulli


def test_history_paginates():
    total = 12000

    def handler(req):
        start, length = int(req.url.params["start"]), int(req.url.params["length"])
        rows = [{"i": i} for i in range(start, min(start + length, total))]
        return httpx.Response(200, json={"response": {"result": "success", "data": {
            "recordsFiltered": total, "data": rows}}})

    t = Tautulli("http://t", "k", transport=httpx.MockTransport(handler))
    assert len(t.history("1", "2025-01-01")) == total
