"""Construct a node from explicit mock or qualified hardware configuration."""

from __future__ import annotations

from contextlib import suppress
from functools import partial

from dexim.core.messages import HandState, TopicBuilder
from dexim.core.nodes import TopicSubscriber

from dexim.sharpa.interface import (
    MockSharpaInterface,
    SharpaInterface,
    load_hardware_profile,
)
from dexim.sharpa.model import mock_model
from dexim.sharpa.node.node import SharpaControlNode
from dexim.sharpa.node.retargeter import MockSolver, NativeSolver, Retargeter


def build_node(config, *, sdk_session=None, **node_options) -> SharpaControlNode:
    """Build workers without connecting to a physical device."""
    profile = None
    interface = retargeter = subscriber = None
    try:
        if config.interface.mode == "mock":
            model = mock_model(config.sharpa.side)
            interface = MockSharpaInterface(
                model=model,
                command_timeout_s=config.command_timeout_s,
                feedback_timeout_s=config.feedback_timeout_s,
            )
            backend = partial(
                MockSolver,
                joint_names=model.names,
                lower=model.lower,
                upper=model.upper,
            )
            retargeter = Retargeter(
                config.sharpa.side,
                config.sharpa.get_glove_id(),
                result_timeout_s=config.sharpa.retargeting.result_timeout_s,
                backend_factory=backend,
            )
        else:
            if not config.interface.profile or not config.interface.sdk_root:
                raise ValueError("hardware requires interface.profile and sdk_root")
            model, profile = load_hardware_profile(
                config.interface.profile, config.interface.serial, config.sharpa.side
            )
            retargeting = config.sharpa.retargeting
            limits = dict(zip(model.names, zip(model.lower, model.upper)))
            backend = partial(NativeSolver, position_limits=limits)
            if retargeting.backend == "vector":
                from dexim.sharpa.node.vector_solver import VectorSolver

                if not retargeting.neutral_alignment:
                    raise ValueError("vector retargeting requires a captured neutral alignment")
                backend = partial(
                    VectorSolver, position_limits=limits,
                    alignment_path=retargeting.neutral_alignment,
                )
            retargeter = Retargeter(
                config.sharpa.side,
                config.sharpa.get_glove_id(),
                assets_dir=retargeting.assets_dir,
                result_timeout_s=retargeting.result_timeout_s,
                backend_factory=backend,
            )
            interface = SharpaInterface(
                model,
                serial=config.interface.serial,
                sdk_root=config.interface.sdk_root,
                profile=profile,
                command_timeout_s=config.command_timeout_s,
                feedback_timeout_s=config.feedback_timeout_s,
                stop_timeout_s=config.stop_timeout_s,
                sdk_session=sdk_session,
            )
        topic = TopicBuilder().observation.hand_state(
            config.subscriber.source_node_id, config.sharpa.side
        )
        subscriber = TopicSubscriber(
            config.subscriber.address,
            topic,
            HandState,
            config.subscriber.timeout_ms,
        )
        return SharpaControlNode(
            config,
            interface=interface,
            retargeter=retargeter,
            subscriber=subscriber,
            hardware_profile=profile,
            **node_options,
        )
    except BaseException:
        for component in (subscriber, interface, retargeter):
            if component is not None:
                # Attempt every cleanup while preserving the construction failure.
                with suppress(Exception):
                    component.close()
        raise
