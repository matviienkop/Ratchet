"""Texts Ratchet writes into the task conversation. Russian unless RATCHET_LANGUAGE is `en`."""
import os

REASONS = {
    "ru": {
        "billing": "провайдер сообщил об исчерпании средств или квоты",
        "rate_limit": "достигнут лимит запросов или квоты",
        "upstream_rate_limit": "достигнут лимит вышестоящего провайдера",
        "overloaded": "модель перегружена", "server_error": "сбой сервиса",
        "timeout": "провайдер не ответил вовремя", "model_not_found": "модель недоступна",
        "model_entitlement": "модель недоступна по подписке", "auth": "ошибка авторизации",
        "auth_permanent": "провайдер отклонил авторизацию",
        "content_policy_blocked": "фильтр безопасности провайдера отклонил запрос",
    },
    "en": {
        "billing": "the provider reports that funds or quota ran out",
        "rate_limit": "the request or quota limit was reached",
        "upstream_rate_limit": "the upstream provider's limit was reached",
        "overloaded": "the model is overloaded", "server_error": "the service failed",
        "timeout": "the provider did not answer in time", "model_not_found": "the model is unavailable",
        "model_entitlement": "the subscription does not include the model", "auth": "authorization failed",
        "auth_permanent": "the provider rejected the authorization",
        "content_policy_blocked": "the provider's safety filter refused the request",
    },
}

TEXTS = {
    "ru": {
        "model.switch": "{lane}: {model} ({provider}) недоступна — {reason}. Переключаюсь на {new_model} ({new_provider}).",
        "decision.accept": "принято", "decision.changes": "нужны исправления",
        "decision.owner": "решение владельца", "decision.incomplete": "ревью не завершено",
        "round.header": "Ревью · раунд {n} · {decision}",
        "round.findings": "Замечаний в отчётах этого раунда: {count}.",
        "round.same-provider": "Оба независимых ревьювера от одного провайдера: {models}.",
        "round.single-reviewer": "Ревью одним ревьюером: провайдер второго недоступен. {details}",
        "round.missing": "Нет отчёта от {names}.",
        "finding.location": "Место: {location}",
        "finding.rating": "{name}: {kind}, важность {severity}, уверенность {confidence}. {impact}",
        "finding.coordinator": "Координатор: {impact} · {path}",
        "round.blocking": "Требуют исправления: {keys}",
        "route.switch": "Ревью, раунд {n} · {slot}: {source} → {target}. Причина: {reason}",
    },
    "en": {
        "model.switch": "{lane}: {model} ({provider}) is unavailable: {reason}. Switching to {new_model} ({new_provider}).",
        "decision.accept": "accepted", "decision.changes": "changes needed",
        "decision.owner": "owner's decision", "decision.incomplete": "review not finished",
        "round.header": "Review · round {n} · {decision}",
        "round.findings": "Findings in this round's reports: {count}.",
        "round.same-provider": "Both independent reviewers are from one provider: {models}.",
        "round.single-reviewer": "Review by one reviewer: the other's provider is unavailable. {details}",
        "round.missing": "No report from {names}.",
        "finding.location": "Location: {location}",
        "finding.rating": "{name}: {kind}, severity {severity}, confidence {confidence}. {impact}",
        "finding.coordinator": "Coordinator: {impact} · {path}",
        "round.blocking": "Must be fixed: {keys}",
        "route.switch": "Review, round {n} · {slot}: {source} → {target}. Reason: {reason}",
    },
}


def language():
    return "en" if os.environ.get("RATCHET_LANGUAGE", "").strip().lower() == "en" else "ru"


def reason(key):
    return REASONS[language()][key]


def text(key, **values):
    return TEXTS[language()][key].format(**values)
