"""Состояние живых запусков ядра: кто идёт, где ждёт подтверждения."""
import httpx
from typing import Any, Dict, List, Optional

from core.security import auth_headers, load_or_create_core_token
from ui.core_bridge.transport import core_http_client


class RunApiClient:
    def __init__(self, base_url: str = 'http://127.0.0.1:5000'):
        self.base_url = base_url

    def _get(self, path: str, **params) -> Dict[str, Any]:
        with core_http_client(self.base_url, timeout=httpx.Timeout(6.0, connect=2.0)) as client:
            response = client.get(self.base_url + path, params=params or None,
                                  headers=auth_headers(load_or_create_core_token()))
            response.raise_for_status()
            return response.json() if response.content else {}

    def list_runs(self, session_id: Optional[str] = None, branch: Optional[str] = None,
                  include_finished: bool = True) -> List[Dict[str, Any]]:
        params = {'include_finished': 1 if include_finished else 0}
        if session_id:
            params['session_id'] = session_id
        if branch:
            params['branch'] = branch
        return list(self._get('/v1/chat/runs', **params).get('runs') or [])

    def run_state(self, run_id: str) -> Dict[str, Any]:
        return self._get(f'/v1/chat/runs/{run_id}')


run_api = RunApiClient()
