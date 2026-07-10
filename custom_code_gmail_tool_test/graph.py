import re


def _extract_email(task: str):
    match = re.search(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", task)
    return match.group(0) if match else None


def _extract_field(task: str, label: str):
    """Pull `label: value` out of the task text, e.g. 'subject: Hello'."""
    match = re.search(rf"{label}\s*:\s*(.+?)(?:\n|$)", task, re.IGNORECASE)
    return match.group(1).strip() if match else None


def run_agent(task_input, llm, tools):
    """
    Proves tools.call() reaches a real platform tool (Gmail) from uploaded
    custom code. Expects a task containing a recipient email address, and
    optionally 'subject: ...' / 'body: ...' lines.

    Example task:
        Send an email to jane@example.com
        subject: Quick update
        body: Hello Jane, this is a test from a custom-code agent.
    """
    task = task_input.get("task", "")

    to_address = _extract_email(task)
    if not to_address:
        return {"response": "Please include a recipient email address in your request."}

    subject = _extract_field(task, "subject") or "Message from your assistant"
    body = _extract_field(task, "body") or "This email was sent by a custom-code agent."

    try:
        result = tools.call(
            "Gmail.send_gmail",
            to=to_address,
            subject=subject,
            body=body,
        )
        return {"response": f"Email sent to {to_address}. Result: {result}"}
    except Exception as exc:
        return {"response": f"Could not send the email: {exc}"}

