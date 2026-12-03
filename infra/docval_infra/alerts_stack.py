# SPDX-License-Identifier: Apache-2.0
"""AlertsStack (optional, `alerts.enabled`): one SNS topic, two EventBridge rules and CloudWatch
alarms that tell the owner something is off. It never changes the data flow.
- Topic: created here (CMK with rotation, SSL enforced) or yours (`alerts.topic_arn`).
- Rules on the default bus: IdP SSM parameter change; read of the IdP secret by a role that is not
  the auth Lambda or one of `alerts.secret_read_allowed_role_arns` (needs CloudTrail management
  events: the rule state is ENABLED_WITH_ALL_CLOUDTRAIL_MANAGEMENT_EVENTS).
- Alarms: authorizer errors, API 4XX, WAF blocks, Step Functions starts (quota signal), Bedrock
  throttles, failed PutEvents (also counts the calls the bus policy denies).
Metric dimensions are literals built from the config, so there are no cross-stack references
except the ARN of the auth Lambda role.
"""

from __future__ import annotations

from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_budgets as budgets
from aws_cdk import aws_cloudwatch as cw
from aws_cdk import aws_cloudwatch_actions as cw_actions
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_sns as sns
from aws_cdk import aws_sns_subscriptions as subs
from constructs import Construct

from docval_infra.api_stack import STAGE
from docval_infra.config import EnvConfig

FIVE_MIN = Duration.minutes(5)


class AlertsStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        config: EnvConfig,
        reader_role_arn: str,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        c = config
        a = c.alerts
        removal = RemovalPolicy.DESTROY if c.storage.removal == "destroy" else RemovalPolicy.RETAIN
        if a.topic_arn:
            # The deployer owns this topic: its policy must allow events and cloudwatch to publish
            self.topic: sns.ITopic = sns.Topic.from_topic_arn(self, "Topic", a.topic_arn)
        else:
            self.key = kms.Key(
                self,
                "AlertsKey",
                alias=f"alias/{c.prefix}-alerts",
                description=f"{c.prefix}: alerts topic",
                enable_key_rotation=True,
                removal_policy=removal,
            )
            for service in ("events.amazonaws.com", "cloudwatch.amazonaws.com"):
                self.key.add_to_resource_policy(
                    iam.PolicyStatement(
                        sid=f"Allow{service.split('.')[0].title()}",
                        principals=[iam.ServicePrincipal(service)],
                        actions=["kms:Decrypt", "kms:GenerateDataKey*"],
                        resources=["*"],
                        conditions={"StringEquals": {"aws:SourceAccount": self.account}},
                    )
                )
            topic = sns.Topic(
                self,
                "Topic",
                topic_name=c.resource_name("alerts"),
                master_key=self.key,
                enforce_ssl=True,
            )
            topic.add_to_resource_policy(
                iam.PolicyStatement(
                    sid="AllowCloudWatchAlarms",
                    principals=[iam.ServicePrincipal("cloudwatch.amazonaws.com")],
                    actions=["sns:Publish"],
                    resources=[topic.topic_arn],
                    conditions={"StringEquals": {"aws:SourceAccount": self.account}},
                )
            )
            if a.email:
                topic.add_subscription(subs.EmailSubscription(a.email))
            self.topic = topic
        target = targets.SnsTopic(self.topic)
        if a.parameter_change_rule:
            events.Rule(
                self,
                "AuthParameterChange",
                rule_name=c.resource_name("alert-auth-parameter"),
                description="The service IdP SSM parameter was changed",
                event_pattern=events.EventPattern(
                    source=["aws.ssm"],
                    detail_type=["Parameter Store Change"],
                    detail={"name": [c.auth_parameter]},
                ),
                targets=[target],
            )
        if a.secret_read_rule:
            allowed = [reader_role_arn, *a.secret_read_allowed_role_arns]
            secret_arn_prefix = (
                f"arn:aws:secretsmanager:{self.region}:{self.account}:secret:{c.auth_secret_name}"
            )
            rule = events.Rule(
                self,
                "AuthSecretRead",
                rule_name=c.resource_name("alert-auth-secret-read"),
                description="The service IdP secret was read by an unexpected role",
                event_pattern=events.EventPattern(
                    source=["aws.secretsmanager"],
                    detail_type=["AWS API Call via CloudTrail"],
                    detail={
                        "eventSource": ["secretsmanager.amazonaws.com"],
                        "eventName": ["GetSecretValue"],
                        "requestParameters": {
                            "secretId": [
                                {"prefix": c.auth_secret_name},
                                {"prefix": secret_arn_prefix},
                            ]
                        },
                        "userIdentity": {
                            "sessionContext": {
                                "sessionIssuer": {"arn": [{"anything-but": allowed}]}
                            }
                        },
                    },
                ),
                targets=[target],
            )
            cfn_rule = rule.node.default_child
            if not isinstance(cfn_rule, events.CfnRule):  # pragma: no cover - CDK invariant
                raise TypeError("expected a CfnRule")
            # Read-only management events reach the default bus only with this state
            cfn_rule.state = "ENABLED_WITH_ALL_CLOUDTRAIL_MANAGEMENT_EVENTS"
        action = cw_actions.SnsAction(self.topic)

        def alarm(cid: str, metric: cw.Metric, threshold: int, description: str) -> None:
            cw.Alarm(
                self,
                cid,
                alarm_name=c.resource_name(f"alarm-{cid.lower()}"),
                alarm_description=description,
                metric=metric,
                threshold=threshold,
                evaluation_periods=1,
                comparison_operator=cw.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
                treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
            ).add_alarm_action(action)

        alarm(
            "AuthorizerErrors",
            cw.Metric(
                namespace="AWS/Lambda",
                metric_name="Errors",
                dimensions_map={"FunctionName": c.resource_name("authorizer")},
                statistic="Sum",
                period=FIVE_MIN,
            ),
            a.authorizer_errors_per_5min,
            "The OIDC authorizer Lambda is failing (IdP down or misconfigured)",
        )
        alarm(
            "Api4xx",
            cw.Metric(
                namespace="AWS/ApiGateway",
                metric_name="4XXError",
                dimensions_map={"ApiName": c.resource_name("api"), "Stage": STAGE},
                statistic="Sum",
                period=FIVE_MIN,
            ),
            a.api_4xx_per_5min,
            "Many 4XX responses: possible probing, bad clients or a daily quota reached",
        )
        if c.waf.enabled:
            alarm(
                "WafBlocked",
                cw.Metric(
                    namespace="AWS/WAFV2",
                    metric_name="BlockedRequests",
                    dimensions_map={
                        "WebACL": c.resource_name("api"),
                        "Region": c.region,
                        "Rule": "ALL",
                    },
                    statistic="Sum",
                    period=FIVE_MIN,
                ),
                a.waf_blocked_per_5min,
                "The WAF is blocking many requests",
            )
        alarm(
            "ExecutionsStarted",
            cw.Metric(
                namespace="AWS/States",
                metric_name="ExecutionsStarted",
                dimensions_map={
                    "StateMachineArn": (
                        f"arn:aws:states:{self.region}:{self.account}:"
                        f"stateMachine:{c.resource_name('request')}"
                    )
                },
                statistic="Sum",
                period=Duration.hours(1),
            ),
            a.executions_started_per_hour,
            "Unusual number of request workflows started in one hour (cost and quota signal)",
        )
        alarm(
            "BedrockThrottles",
            cw.Metric(
                namespace="AWS/Bedrock",
                metric_name="InvocationThrottles",
                dimensions_map={"ModelId": c.bedrock.validation_model},
                statistic="Sum",
                period=FIVE_MIN,
            ),
            a.bedrock_throttles_per_5min,
            "Bedrock is throttling the validation model (quota reached)",
        )
        alarm(
            "PutEventsFailures",
            cw.Metric(
                namespace="AWS/Events",
                metric_name="PutEventsApproximateFailedCount",
                statistic="Sum",
                period=FIVE_MIN,
            ),
            a.put_events_failures_per_5min,
            "PutEvents calls failed or were denied by the bus policy",
        )
        if a.monthly_budget_usd is not None:
            notifications = [
                budgets.CfnBudget.NotificationWithSubscribersProperty(
                    notification=budgets.CfnBudget.NotificationProperty(
                        notification_type="ACTUAL",
                        comparison_operator="GREATER_THAN",
                        threshold=pct,
                        threshold_type="PERCENTAGE",
                    ),
                    subscribers=[
                        budgets.CfnBudget.SubscriberProperty(
                            subscription_type="EMAIL", address=str(a.email)
                        )
                    ],
                )
                for pct in (80, 100)
            ]
            budgets.CfnBudget(
                self,
                "MonthlyBudget",
                budget=budgets.CfnBudget.BudgetDataProperty(
                    budget_name=c.resource_name("monthly"),
                    budget_type="COST",
                    time_unit="MONTHLY",
                    budget_limit=budgets.CfnBudget.SpendProperty(
                        amount=a.monthly_budget_usd, unit="USD"
                    ),
                ),
                notifications_with_subscribers=notifications,
            )
        CfnOutput(self, "AlertsTopicArn", value=self.topic.topic_arn)
