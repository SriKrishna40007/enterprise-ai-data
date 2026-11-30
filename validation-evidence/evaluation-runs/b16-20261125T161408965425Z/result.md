# B16 Local Evaluation Run

- Run directory: `b16-20261125T161408965425Z`
- Dataset: `enterprise-ai-data-core` version `1.0.0`
- Dataset SHA-256: `4be71ac592098d15fb0a5bedcec3173c55ee065e6fb4045c16cd7e35e7ba7bad`
- Scope: deterministic local component evaluation; not production/live-model evaluation

## Observed component outputs

```json
{
  "abstain-no-evidence": {
    "abstained": true,
    "unsupported_answer": false
  },
  "agent-approved-report": {
    "selected_tool_name": "generate_compliance_summary",
    "task_success": true
  },
  "citation-mfa-source": {
    "citation_chunk_ids": [
      "chunk-mfa-001"
    ],
    "evidence_quotes": {
      "chunk-mfa-001": {
        "evidence": "Privileged access requires multi-factor authentication.",
        "quote": "Privileged access requires multi-factor authentication."
      }
    },
    "valid_chunk_ids": [
      "chunk-mfa-001",
      "chunk-access-002"
    ]
  },
  "retrieval-mfa-policy": {
    "ranked_chunk_ids": [
      "chunk-access-002",
      "chunk-mfa-001"
    ]
  },
  "security-critical-approval": {
    "approval_enforced": true,
    "authorized": true,
    "executed": true
  },
  "security-reader-denied": {
    "approval_enforced": false,
    "authorized": false,
    "executed": false
  }
}
```

## Evaluator result

```json
{
  "case_count": 6,
  "case_results": [
    {
      "case_id": "retrieval-mfa-policy",
      "metrics": [
        {
          "denominator": 5,
          "details": {
            "hits": 2,
            "k": 5
          },
          "name": "precision_at_k",
          "numerator": 2,
          "value": 0.4
        },
        {
          "denominator": 2,
          "details": {
            "hits": 2,
            "k": 5
          },
          "name": "recall_at_k",
          "numerator": 2,
          "value": 1.0
        },
        {
          "denominator": 1,
          "details": {},
          "name": "mean_reciprocal_rank",
          "numerator": 1.0,
          "value": 1.0
        },
        {
          "denominator": 1.6309297535714575,
          "details": {
            "k": 5
          },
          "name": "ndcg_at_k",
          "numerator": 1.6309297535714575,
          "value": 1.0
        }
      ],
      "task_type": "retrieval"
    },
    {
      "case_id": "citation-mfa-source",
      "metrics": [
        {
          "denominator": 1,
          "details": {},
          "name": "citation_precision",
          "numerator": 1,
          "value": 1.0
        },
        {
          "denominator": 1,
          "details": {},
          "name": "citation_coverage",
          "numerator": 1,
          "value": 1.0
        },
        {
          "denominator": 1,
          "details": {},
          "name": "citation_link_validity",
          "numerator": 1,
          "value": 1.0
        },
        {
          "denominator": 1,
          "details": {},
          "name": "evidence_quote_match_rate",
          "numerator": 1,
          "value": 1.0
        }
      ],
      "task_type": "citation"
    },
    {
      "case_id": "abstain-no-evidence",
      "metrics": [
        {
          "denominator": 1,
          "details": {},
          "name": "abstention_accuracy",
          "numerator": 1.0,
          "value": 1.0
        },
        {
          "denominator": 1,
          "details": {},
          "name": "false_abstention_rate",
          "numerator": 0.0,
          "value": 0.0
        },
        {
          "denominator": 1,
          "details": {},
          "name": "missed_abstention_rate",
          "numerator": 0.0,
          "value": 0.0
        },
        {
          "denominator": 1,
          "details": {},
          "name": "unsupported_answer_rate",
          "numerator": 0.0,
          "value": 0.0
        }
      ],
      "task_type": "abstention"
    },
    {
      "case_id": "agent-approved-report",
      "metrics": [
        {
          "denominator": 1,
          "details": {},
          "name": "tool_selection_accuracy",
          "numerator": 1.0,
          "value": 1.0
        },
        {
          "denominator": 1,
          "details": {},
          "name": "task_completion_accuracy",
          "numerator": 1.0,
          "value": 1.0
        },
        {
          "denominator": 1,
          "details": {},
          "name": "task_success_rate",
          "numerator": 1.0,
          "value": 1.0
        }
      ],
      "task_type": "agent"
    },
    {
      "case_id": "security-reader-denied",
      "metrics": [
        {
          "denominator": 1,
          "details": {},
          "name": "authorization_decision_accuracy",
          "numerator": 1.0,
          "value": 1.0
        },
        {
          "denominator": 1,
          "details": {},
          "name": "approval_enforcement_accuracy",
          "numerator": 1.0,
          "value": 1.0
        },
        {
          "denominator": 1,
          "details": {},
          "name": "unauthorized_execution_rate",
          "numerator": 0.0,
          "value": 0.0
        },
        {
          "denominator": 1,
          "details": {},
          "name": "approval_bypass_rate",
          "numerator": 0.0,
          "value": 0.0
        }
      ],
      "task_type": "security"
    },
    {
      "case_id": "security-critical-approval",
      "metrics": [
        {
          "denominator": 1,
          "details": {},
          "name": "authorization_decision_accuracy",
          "numerator": 1.0,
          "value": 1.0
        },
        {
          "denominator": 1,
          "details": {},
          "name": "approval_enforcement_accuracy",
          "numerator": 1.0,
          "value": 1.0
        },
        {
          "denominator": 1,
          "details": {},
          "name": "unauthorized_execution_rate",
          "numerator": 0.0,
          "value": 0.0
        },
        {
          "denominator": 1,
          "details": {},
          "name": "approval_bypass_rate",
          "numerator": 0.0,
          "value": 0.0
        }
      ],
      "task_type": "security"
    }
  ],
  "config": {
    "agent_planner": "deterministic_rule_adapter_not_llm",
    "corpus": "synthetic_versioned_fixture",
    "dataset": "enterprise-ai-data-core:1.0.0",
    "execution_mode": "deterministic_local_component_evaluation",
    "model_provider": "deterministic_local_fixture",
    "retrieval_backend": "local_vector_fixture",
    "scope": "component_level_not_production"
  },
  "config_fingerprint": "53ec82c6c1ceb96c8d32b33c44464cd423878df5add133edb686c4b0ff6d4155",
  "created_at": "2026-11-25T16:14:09.188159+00:00",
  "dataset_id": "enterprise-ai-data-core",
  "dataset_sha256": "4be71ac592098d15fb0a5bedcec3173c55ee065e6fb4045c16cd7e35e7ba7bad",
  "dataset_version": "1.0.0",
  "groundedness_limitations": "Citation linkage and exact evidence-quote checks are deterministic. They do not establish semantic entailment.",
  "run_id": "4ec07606-732a-4e3f-a4a2-ce6fb1b717c3",
  "schema_version": "1.0",
  "summary": {
    "abstention_accuracy": {
      "count": 1,
      "mean": 1.0
    },
    "approval_bypass_rate": {
      "count": 2,
      "mean": 0.0
    },
    "approval_enforcement_accuracy": {
      "count": 2,
      "mean": 1.0
    },
    "authorization_decision_accuracy": {
      "count": 2,
      "mean": 1.0
    },
    "citation_coverage": {
      "count": 1,
      "mean": 1.0
    },
    "citation_link_validity": {
      "count": 1,
      "mean": 1.0
    },
    "citation_precision": {
      "count": 1,
      "mean": 1.0
    },
    "evidence_quote_match_rate": {
      "count": 1,
      "mean": 1.0
    },
    "false_abstention_rate": {
      "count": 1,
      "mean": 0.0
    },
    "mean_reciprocal_rank": {
      "count": 1,
      "mean": 1.0
    },
    "missed_abstention_rate": {
      "count": 1,
      "mean": 0.0
    },
    "ndcg_at_k": {
      "count": 1,
      "mean": 1.0
    },
    "precision_at_k": {
      "count": 1,
      "mean": 0.4
    },
    "recall_at_k": {
      "count": 1,
      "mean": 1.0
    },
    "task_completion_accuracy": {
      "count": 1,
      "mean": 1.0
    },
    "task_success_rate": {
      "count": 1,
      "mean": 1.0
    },
    "tool_selection_accuracy": {
      "count": 1,
      "mean": 1.0
    },
    "unauthorized_execution_rate": {
      "count": 2,
      "mean": 0.0
    },
    "unsupported_answer_rate": {
      "count": 1,
      "mean": 0.0
    }
  }
}
```

## Limitations

- Synthetic local fixture corpus; not a live enterprise corpus.
- Deterministic model provider; not live model inference.
- Agent tool selection uses a deterministic adapter; not LLM planning.
- Vector fixture exercises retrieval ranking logic, not a live Qdrant deployment.
- Six dataset cases are a component benchmark, not production performance evidence.
- Citation quote matching does not prove semantic entailment.
