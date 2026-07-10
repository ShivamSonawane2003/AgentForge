def run_agent(task_input, llm, tools):
    """
    Required entry point — the platform calls this exact function.

    task_input -> {"task": "<the user's request text>"}
    llm        -> {"provider": ..., "model": ...}
    tools      -> whatever tools_config was resolved for this call

    Must return: {"response": "<text>"}
    """
    task = task_input.get("task", "")
    provider = llm.get("provider", "unknown")
    model = llm.get("model", "unknown")
    return {
        "response": (
            f"Hello from your custom-code agent! "
            f"You asked: '{task}'. "
            f"Running on {provider}/{model}."
        )
    }

