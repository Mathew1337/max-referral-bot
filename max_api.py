import os
import time
import threading
import httpx


class MaxApiError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(f"MAX HTTP {code}")


class MaxApiClient:
    def __init__(self):
        self.mock = os.getenv("MAX_MODE", "mock") == "mock"
        self.lock = threading.Lock()
        self.last = 0
        self.http = httpx.Client(base_url="https://platform-api2.max.ru", timeout=8,
            headers={"Authorization": os.getenv("MAX_TOKEN","")})

    def request(self, method, path, **kwargs):
        with self.lock:
            time.sleep(max(0, self.last + 0.12 - time.monotonic()))
            self.last = time.monotonic()
        try:
            r = self.http.request(method,path,**kwargs)
            if not r.is_success:
                raise MaxApiError(r.status_code)
            return r.json()
        except (httpx.HTTPError, ValueError):
            raise MaxApiError(0) from None

    def membership(self, channel, uid):
        if self.mock:
            return str(uid) in os.getenv("MOCK_MEMBERS","").split(",")
        result = self.request("GET",f"/chats/{channel}/members",params={"user_ids":uid})
        if not isinstance(result,dict) or not isinstance(result.get("members"),list):
            raise MaxApiError(0)
        return any(isinstance(m,dict) and m.get("user_id")==uid and m.get("is_bot") is False for m in result["members"])

    def send(self, uid, body, callback=None):
        if self.mock:
            return
        if callback:
            self.request("POST","/answers",params={"callback_id":callback},json={"message":body})
        else:
            self.request("POST","/messages",params={"user_id":uid},json=body)

