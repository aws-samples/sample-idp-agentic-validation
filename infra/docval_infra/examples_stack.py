# SPDX-License-Identifier: Apache-2.0
"""EXAMPLE: a consumer of the bus for channel `whatsapp` (examples/notification-consumer).

Deployed only with `examples.enabled: true`. It shows where to connect a channel: a rule on the
bus with `detail.channels` and a target. Replace the Lambda's TODO with your sending code.
"""

from __future__ import annotations

from aws_cdk import Duration, Stack
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from constructs import Construct

from docval_infra.app import ROOT
from docval_infra.config import EnvConfig
from docval_infra.events_stack import channel_pattern
from docval_infra.lambdas import dlq, python_function

EXAMPLE_CHANNEL = "whatsapp"


class NotificationConsumerStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        config: EnvConfig,
        bus: events.IEventBus,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        c = config
        dead = dlq(self, "ConsumerDlq", c.resource_name("example-consumer-dlq"))
        fn = python_function(
            self,
            "Consumer",
            name=c.resource_name("example-consumer"),
            description=f"EXAMPLE: consumer of channel '{EXAMPLE_CHANNEL}' (replace the TODO)",
            code=ROOT / "examples" / "notification-consumer",
            handler="handler.handler",
            env={},
            timeout=Duration.seconds(10),
        )
        events.Rule(
            self,
            "ToConsumer",
            rule_name=c.resource_name(f"example-{EXAMPLE_CHANNEL}-consumer"),
            description=f"EXAMPLE: events for channel '{EXAMPLE_CHANNEL}' → consumer Lambda",
            event_bus=bus,
            event_pattern=channel_pattern(EXAMPLE_CHANNEL),
            targets=[
                targets.LambdaFunction(
                    fn, dead_letter_queue=dead, retry_attempts=2, max_event_age=Duration.hours(6)
                )
            ],
        )
