# SPDX-License-Identifier: Apache-2.0
"""EventsStack: the custom bus `<prefix>-idp-events`, open to other applications.

- Rule `idp-audit`: every event of the bus → CloudWatch Logs (native target, no Lambda).
- One EXAMPLE rule per channel (`detail.channels` contains it), with no target: consumers attach
  a target or copy the pattern. The portal never creates rules.
"""

from __future__ import annotations

from aws_cdk import CfnOutput, RemovalPolicy, Stack
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_logs as logs
from constructs import Construct

from docval.events import DETAIL_TYPES, SOURCE
from docval_infra.config import EnvConfig

RETENTION = {
    1: logs.RetentionDays.ONE_DAY,
    7: logs.RetentionDays.ONE_WEEK,
    30: logs.RetentionDays.ONE_MONTH,
    90: logs.RetentionDays.THREE_MONTHS,
    180: logs.RetentionDays.SIX_MONTHS,
    365: logs.RetentionDays.ONE_YEAR,
}


def channel_pattern(channel: str) -> events.EventPattern:
    return events.EventPattern(source=[SOURCE], detail={"channels": [channel]})


class EventsStack(Stack):
    def __init__(
        self, scope: Construct, construct_id: str, *, config: EnvConfig, key: kms.IKey, **kwargs
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        c = config
        self.bus = events.EventBus(self, "IdpEvents", event_bus_name=c.event_bus_name)
        retention = next(
            (v for days, v in sorted(RETENTION.items()) if days >= c.events.audit_retention_days),
            logs.RetentionDays.TEN_YEARS,
        )
        self.audit_logs = logs.LogGroup(
            self,
            "AuditLogs",
            log_group_name=f"/aws/events/{c.resource_name('idp-audit')}",
            retention=retention,
            encryption_key=key,
            removal_policy=RemovalPolicy.DESTROY,
        )
        # Native target (AWS::Logs::ResourcePolicy + rule target): the CDK CloudWatchLogGroup
        # target would add a custom-resource Lambda only to write this same policy
        logs.ResourcePolicy(
            self,
            "AuditLogsPolicy",
            resource_policy_name=c.resource_name("idp-audit"),
            policy_statements=[
                iam.PolicyStatement(
                    principals=[
                        iam.ServicePrincipal("events.amazonaws.com"),
                        iam.ServicePrincipal("delivery.logs.amazonaws.com"),
                    ],
                    actions=["logs:CreateLogStream", "logs:PutLogEvents"],
                    resources=[f"{self.audit_logs.log_group_arn}"],
                )
            ],
        )
        audit = events.Rule(
            self,
            "Audit",
            rule_name=c.resource_name("idp-audit"),
            description="Every doc-validator event → CloudWatch Logs (audit)",
            event_bus=self.bus,
            event_pattern=events.EventPattern(source=[SOURCE], detail_type=list(DETAIL_TYPES)),
        )
        cfn_audit = audit.node.default_child
        if not isinstance(cfn_audit, events.CfnRule):  # pragma: no cover - CDK invariant
            raise TypeError("expected a CfnRule")
        cfn_audit.targets = [
            events.CfnRule.TargetProperty(id="AuditLogs", arn=self.audit_logs.log_group_arn)
        ]
        self.channel_rules = {
            ch: events.Rule(
                self,
                f"Channel{ch.title().replace('-', '').replace('_', '')}",
                rule_name=c.resource_name(f"idp-notifications-{ch}"),
                description=f"EXAMPLE: events for channel '{ch}'. Attach your target here.",
                event_bus=self.bus,
                event_pattern=channel_pattern(ch),
                enabled=True,
            )
            for ch in c.events.example_channels
        }
        CfnOutput(self, "EventBusName", value=self.bus.event_bus_name)
        CfnOutput(self, "EventBusArn", value=self.bus.event_bus_arn)
        CfnOutput(self, "AuditLogGroup", value=self.audit_logs.log_group_name)
