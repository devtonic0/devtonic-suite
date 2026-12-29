"""Optional desktop controls for the pinned Session. Imported only on its chat worker."""
from devtonic.session import Session, _create_agent

from .turn_plan import wants_plan


_PLAN = ('For multi-step requests start a fresh public todo_list with merge=false, then update it as you work. '
         'Use short single-line task descriptions. Only mark work done when verified. Do not include private data. '
         'This checklist is in memory. You cannot run commands, browse, or read or edit project files directly.')
_ENV = ('If the user needs to configure a missing project environment variable, explain why, then put '
        'DEVTONIC_ENV_REQUEST: NAME on a separate line, replacing NAME with the variable name. '
        'Never ask for or repeat the value. Suite can offer a local masked editor. You cannot read the value.')


class StudioSession(Session):
    """Keep Session's lock, captured context, cancellation, history and redacted outcome.

    The pinned adapter has only a status callback. Bind presentation and the
    checklist on this one private Agent inside its own context, not via a
    global registry, config mutation or a CLI process. Review never uses this.
    """
    def configure(self, options, plan):
        self._options, self._plan = options, plan

    def _run(self, text):
        from agent.runtime_cwd import set_session_cwd
        from hermes_constants import parse_reasoning_effort
        from tools.todo_tool import TODO_SCHEMA

        if self._agent is None:
            if not self._route.root.is_dir():
                return super()._run(text)
            set_session_cwd(str(self._route.root))
            self._agent = _create_agent(self._route)
        agent = self._agent
        options, plan = self._options, self._plan
        mode = options['agent.tool_use_enforcement']
        planning = wants_plan(mode, text)
        # Compression reads this store even without tools. An empty checklist
        # is intentional, not a request to restore the last turn from history.
        agent._todo_store = plan.store
        agent._hydrate_todo_store = lambda history: None
        # No path to the generic executor, including mixed batches and aliases.
        agent._execute_tool_calls = plan.execute if planning else None
        agent.tools = [{'type': 'function', 'function': TODO_SCHEMA}] if planning else []
        agent.valid_tool_names = {'todo_list'} if planning else set()
        agent.max_iterations = options['agent.max_turns']
        agent._tool_use_enforcement = mode
        agent.reasoning_config = parse_reasoning_effort(options['agent.reasoning_effort'])
        agent.stream_delta_callback = plan.delta if options['display.streaming'] else None
        agent.ephemeral_system_prompt = '\n\n'.join(filter(None, (
            options['instructions'], _PLAN if planning else '', _ENV if options['suite.env_prompts'] else '')))
        agent.compression_enabled = options['compression.enabled']
        compressor = agent.context_compressor
        threshold = options['compression.threshold']
        if compressor and compressor._config_threshold_percent != threshold:
            compressor._config_threshold_percent = threshold
            compressor._base_threshold_percent, compressor.threshold_percent, compressor.threshold_tokens = (
                compressor._derive_trigger(compressor.model, compressor.context_length, compressor.provider))
            compressor._apply_threshold_tokens_cap()
        return super()._run(text)
