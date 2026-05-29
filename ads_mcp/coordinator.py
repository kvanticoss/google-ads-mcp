# Copyright 2026 Google LLC.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Module declaring the singleton MCP instance.

The singleton allows other modules to register their tools with the same MCP
server using `@mcp.tool` annotations, thereby 'coordinating' the bootstrapping
of the server.
"""

import logging
import os
from fastmcp import FastMCP
from fastmcp.server.auth.providers.google import GoogleProvider

from ads_mcp.auth import get_allowlist_middleware

logger = logging.getLogger(__name__)

_CLIENT_ID = os.environ.get("GOOGLE_ADS_MCP_OAUTH_CLIENT_ID")
_CLIENT_SECRET = os.environ.get("GOOGLE_ADS_MCP_OAUTH_CLIENT_SECRET")
_BASE_URL = os.environ.get("GOOGLE_ADS_MCP_BASE_URL", "http://localhost:8080")

# Optional email-domain allowlist. Only meaningful under OAuth (HTTP transport);
# in stdio mode there is no authenticated user to restrict.
_allowlist_middleware = get_allowlist_middleware()
_middleware = [_allowlist_middleware] if _allowlist_middleware else []

if _CLIENT_ID and _CLIENT_SECRET:
    auth = GoogleProvider(
        client_id=_CLIENT_ID,
        client_secret=_CLIENT_SECRET,
        base_url=_BASE_URL,
        required_scopes=[
            "openid",
            "https://www.googleapis.com/auth/userinfo.email",
            "https://www.googleapis.com/auth/userinfo.profile",
            "https://www.googleapis.com/auth/adwords",
        ],
    )
    mcp = FastMCP("Google Ads Server", auth=auth, middleware=_middleware)
else:
    if _allowlist_middleware:
        logger.warning(
            "%s is set but OAuth is not configured; the domain allowlist has "
            "no effect in stdio mode.",
            "GOOGLE_ADS_MCP_ALLOWED_DOMAINS",
        )
    mcp = FastMCP("Google Ads Server")
