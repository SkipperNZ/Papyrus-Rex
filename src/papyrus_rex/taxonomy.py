"""Closed, versioned article taxonomy shared by tagging, storage and Telegram."""

from __future__ import annotations

from dataclasses import dataclass

TAXONOMY_VERSION = "2026-08-22-v1"


@dataclass(frozen=True)
class TagDefinition:
    id: str
    label_ru: str
    facet: str
    description: str
    hashtag: str


TAGS = (
    TagDefinition(
        "multi_agent_systems",
        "Мультиагентные системы",
        "architecture",
        "Координация, оркестрация и взаимодействие нескольких агентов.",
        "мультиагентные_системы",
    ),
    TagDefinition(
        "model_architecture",
        "Архитектура моделей",
        "architecture",
        "MoE, attention и изменения самой нейросетевой архитектуры.",
        "архитектура_моделей",
    ),
    TagDefinition(
        "software_engineering_agents",
        "Агенты для разработки ПО",
        "application",
        "Coding, SWE и DevOps agents в целом.",
        "агенты_разработки",
    ),
    TagDefinition(
        "code_review",
        "Код-ревью",
        "application",
        "Генерация, ранжирование и проверка review-комментариев и дефектов.",
        "код_ревью",
    ),
    TagDefinition(
        "gui_agents",
        "GUI-агенты",
        "application",
        "Browser/computer-use и автоматизация пользовательских интерфейсов.",
        "gui_агенты",
    ),
    TagDefinition(
        "deep_research_agents",
        "Агенты глубокого поиска",
        "application",
        "Исследование источников, поиск в интернете и синтез отчётов.",
        "deep_research",
    ),
    TagDefinition(
        "local_deployment",
        "Локальное развёртывание",
        "application",
        "On-device, edge или private deployment локальных моделей.",
        "локальные_модели",
    ),
    TagDefinition(
        "agent_memory",
        "Память агента",
        "capability",
        "Долговременная эпизодическая или семантическая память и состояние агента.",
        "память_агента",
    ),
    TagDefinition(
        "context_management",
        "Управление контекстом",
        "capability",
        "Long context, сжатие истории, выбор и организация контекста.",
        "управление_контекстом",
    ),
    TagDefinition(
        "tool_use",
        "Использование инструментов",
        "capability",
        "Function calling, MCP, API и выполнение внешних действий.",
        "tool_use",
    ),
    TagDefinition(
        "agent_skills",
        "Навыки агентов",
        "capability",
        "Переиспользуемые навыки, их обнаружение, композиция и обучение.",
        "навыки_агентов",
    ),
    TagDefinition(
        "reasoning_enhancement",
        "Усиление рассуждений",
        "capability",
        "Planning, test-time scaling, long-horizon и улучшение reasoning.",
        "рассуждения",
    ),
    TagDefinition(
        "multimodal_reasoning",
        "Мультимодальное рассуждение",
        "capability",
        "Совместное рассуждение по тексту, изображениям, видео или аудио.",
        "мультимодальность",
    ),
    TagDefinition(
        "self_improvement",
        "Самоулучшение",
        "capability",
        "Самоадаптация и изменение стратегий агента на основании опыта.",
        "самоулучшение",
    ),
    TagDefinition(
        "retrieval_augmented_generation",
        "RAG и поиск",
        "method",
        "Извлечение внешних знаний с последующей генерацией.",
        "rag",
    ),
    TagDefinition(
        "reinforcement_learning",
        "Обучение с подкреплением",
        "method",
        "RL, RLVR, GRPO и близкое пост-обучение моделей и агентов.",
        "reinforcement_learning",
    ),
    TagDefinition(
        "synthetic_data_generation",
        "Синтетические данные",
        "method",
        "Генерация обучающих и тестовых наборов моделью.",
        "синтетические_данные",
    ),
    TagDefinition(
        "model_compression",
        "Сжатие моделей",
        "method",
        "Квантизация, дистилляция и pruning моделей.",
        "сжатие_моделей",
    ),
    TagDefinition(
        "agent_reliability",
        "Надёжность агентов",
        "quality",
        "Стабильность траекторий, tool calls и восстановление после ошибок.",
        "надёжность_агентов",
    ),
    TagDefinition(
        "agent_observability",
        "Наблюдаемость агентов",
        "quality",
        "Логи, трассировка, мониторинг и диагностика выполнения.",
        "наблюдаемость_агентов",
    ),
    TagDefinition(
        "agent_testing_qa",
        "Тестирование агентов",
        "quality",
        "Верификация поведения, компонентов и многошаговых траекторий.",
        "тестирование_агентов",
    ),
    TagDefinition(
        "hallucination_mitigation",
        "Снижение галлюцинаций",
        "quality",
        "Обнаружение и уменьшение фактических ошибок моделей.",
        "галлюцинации",
    ),
    TagDefinition(
        "inference_efficiency",
        "Эффективность инференса",
        "quality",
        "Latency, throughput, KV-cache и вычислительная эффективность serving.",
        "эффективность_инференса",
    ),
    TagDefinition(
        "cost_efficiency",
        "Стоимость",
        "quality",
        "Денежная и токенная стоимость работы модели или агента.",
        "стоимость",
    ),
    TagDefinition(
        "model_interpretability",
        "Интерпретируемость",
        "quality",
        "SAE, steering и анализ внутренних представлений и механизмов.",
        "интерпретируемость",
    ),
    TagDefinition(
        "agent_security",
        "Защищённость агентов",
        "risk",
        "Prompt injection, jailbreak, sandboxing и контроль привилегий.",
        "безопасность_агентов",
    ),
    TagDefinition(
        "safety_alignment",
        "Safety и alignment",
        "risk",
        "Ценности, guardrails и предотвращение нежелательных автономных действий.",
        "safety_alignment",
    ),
    TagDefinition(
        "privacy_protection",
        "Защита приватности",
        "risk",
        "Утечки данных, unlearning, differential privacy и персональные данные.",
        "приватность",
    ),
    TagDefinition(
        "agent_evaluation",
        "Оценка агентов",
        "evidence",
        "Оценка агентных траекторий и интерактивного поведения.",
        "оценка_агентов",
    ),
    TagDefinition(
        "benchmarking",
        "Бенчмарки и оценка моделей",
        "evidence",
        "Создание и анализ общих benchmark-датасетов.",
        "бенчмарки",
    ),
)

TAGS_BY_ID = {tag.id: tag for tag in TAGS}
TAG_IDS = frozenset(TAGS_BY_ID)


def labels_for(tag_ids: list[str]) -> list[str]:
    return [TAGS_BY_ID[tag_id].label_ru for tag_id in tag_ids if tag_id in TAGS_BY_ID]


def hashtags_for(tag_ids: list[str]) -> list[str]:
    return [f"#{TAGS_BY_ID[tag_id].hashtag}" for tag_id in tag_ids if tag_id in TAGS_BY_ID]
