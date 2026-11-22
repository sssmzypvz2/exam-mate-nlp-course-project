"""Verified official SDK adapter; signatures and response bodies are never logged."""
import json

from alipay.aop.api.AlipayClientConfig import AlipayClientConfig
from alipay.aop.api.DefaultAlipayClient import DefaultAlipayClient
from alipay.aop.api.request.AlipayTradeCloseRequest import AlipayTradeCloseRequest
from alipay.aop.api.request.AlipayTradeFastpayRefundQueryRequest import (
    AlipayTradeFastpayRefundQueryRequest,
)
from alipay.aop.api.request.AlipayTradePagePayRequest import AlipayTradePagePayRequest
from alipay.aop.api.request.AlipayTradeQueryRequest import AlipayTradeQueryRequest
from alipay.aop.api.request.AlipayTradeRefundRequest import AlipayTradeRefundRequest
from alipay.aop.api.util.SignatureUtils import get_sign_content, verify_with_rsa
from fastapi import HTTPException


class AlipayProvider:
    def __init__(self, runtime):
        self.runtime = runtime
        config = AlipayClientConfig()
        config.app_id = runtime.app_id
        config.app_private_key = runtime.app_private_key
        config.alipay_public_key = runtime.alipay_public_key
        config.server_url = runtime.gateway
        config.charset, config.sign_type, config.timeout = "utf-8", "RSA2", 15
        self.sdk_config = config
        self.client = DefaultAlipayClient(alipay_client_config=config)  # No request/response logger.

    def page(self, order):
        request = AlipayTradePagePayRequest()
        request.biz_content = {"out_trade_no": order.out_trade_no,
            "total_amount": f"{order.amount_cents // 100}.{order.amount_cents % 100:02}",
            "subject": order.title, "seller_id": self.runtime.seller_id,
            "product_code": "FAST_INSTANT_TRADE_PAY", "timeout_express": "15m"}
        request.return_url = self.runtime.return_url
        if self.runtime.notify_url:
            request.notify_url = self.runtime.notify_url
        try:
            return self.client.page_execute(request, http_method="POST")
        except Exception:  # noqa: BLE001 - SDK exception text can contain signed requests
            raise HTTPException(502, "PAYMENT_PROVIDER_UNAVAILABLE") from None

    def call(self, kind, fields):
        classes = {"query": AlipayTradeQueryRequest, "close": AlipayTradeCloseRequest,
                   "refund": AlipayTradeRefundRequest, "refund_query": AlipayTradeFastpayRefundQueryRequest}
        request = classes[kind]()
        request.biz_content = fields
        try:
            # Official SDK verifies the response signature and returns the inner response JSON.
            result = json.loads(self.client.execute(request))
            if not isinstance(result, dict):
                raise TypeError("invalid response")
            return result
        except Exception:  # noqa: BLE001 - SDK exception text can contain buyer details
            raise HTTPException(502, "PAYMENT_PROVIDER_UNAVAILABLE") from None

    def verify(self, params):
        if params.get("app_id") != self.runtime.app_id or params.get("sign_type") != "RSA2":
            return False
        try:
            canonical = {key: value for key, value in params.items()
                         if key not in ("sign", "sign_type") and value != ""}
            content = get_sign_content(canonical).encode("utf-8")
            return verify_with_rsa(self.runtime.alipay_public_key, content, params["sign"])
        except Exception:  # noqa: BLE001 - malformed signatures fail closed
            return False
