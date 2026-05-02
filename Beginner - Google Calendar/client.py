from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from openai import OpenAI

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


load_dotenv()

OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4.1-mini")
SERVER_FILE = Path(__file__).with_name("server.py")

openai_client = OpenAI()


def mcp_tools_to_openai_tools(mcp_tools) -> list[dict[str, Any]]:
    """
    Convert MCP tool definitions into OpenAI tool definitions.
    """
    tools = []

    for tool in mcp_tools:
        input_schema = tool.inputSchema or {
            "type": "object",
            "properties": {},
        }

        tools.append({
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description or "",
                "parameters": input_schema,
            },
        })

    return tools


def tool_result_to_text(result) -> str:
    """
    Convert MCP tool result into plain text for the LLM.
    """
    if not result.content:
        return ""

    parts = []

    for item in result.content:
        if hasattr(item, "text"):
            parts.append(item.text)
        else:
            parts.append(str(item))

    return "\n".join(parts)


def requires_confirmation(tool_name: str) -> bool:
    """
    Require user confirmation before tools that create, update, or delete calendar data.
    """
    write_tools = {
        "create_calendar_event",
        "update_calendar_event",
        "delete_calendar_event",
    }

    return tool_name in write_tools


def create_initial_messages() -> list[dict[str, Any]]:
    """
    Create the persistent conversation history.
    This list will be reused across the whole chat session.
    """
    return [
        {
            "role": "system",
            "content": (
                "You are a helpful Google Calendar assistant. "
                "Use the provided MCP tools to list events, check availability, "
                "find free slots, and create calendar events. "
                "Use list_upcoming_events when the user asks for their schedule without giving a date. "
                "Use list_events only when the user gives a specific date. "
                "Use YYYY-MM-DD for dates and HH:MM 24-hour time. "
                "Default timezone is America/Los_Angeles unless the user says otherwise. "
                "Never invent a date. If a required date or time is missing, ask a follow-up question. "
                "Before creating an event, make sure the title, date, start time, and end time are clear. "
                "When the user confirms something you previously asked, continue from the previous context. "
                "After a tool result is returned, summarize the result clearly for the user."
            ),
        }
    ]


async def run_agent(
    session: ClientSession,
    messages: list[dict[str, Any]],
    openai_tools: list[dict[str, Any]],
) -> str:
    """
    LLM agent loop with persistent conversation history.

    Flow:
    1. Send conversation history and MCP tools to the LLM.
    2. If the LLM requests a tool call, execute it through the MCP server.
    3. Add the tool result back into the conversation.
    4. Ask the LLM again until it gives a final answer.
    """

    for _ in range(5):
        response = openai_client.chat.completions.create(
            model=OPENAI_MODEL,
            messages=messages,
            tools=openai_tools,
            tool_choice="auto",
        )

        assistant_message = response.choices[0].message
        assistant_dict = assistant_message.model_dump(exclude_none=True)

        messages.append(assistant_dict)

        if not assistant_message.tool_calls:
            return assistant_message.content or ""

        for tool_call in assistant_message.tool_calls:
            tool_name = tool_call.function.name

            try:
                tool_args = json.loads(tool_call.function.arguments or "{}")
            except json.JSONDecodeError:
                tool_args = {}

            print(f"\nLLM wants to call MCP tool: {tool_name}")
            print(f"Arguments: {json.dumps(tool_args, indent=2)}")

            if requires_confirmation(tool_name):
                user_confirmation = input(
                    "\nThis will modify your Google Calendar. Allow it? (yes/no): "
                )

                if user_confirmation.strip().lower() not in {"yes", "y"}:
                    tool_output = "User denied permission. Do not create, update, or delete the event."
                else:
                    result = await session.call_tool(tool_name, tool_args)
                    tool_output = tool_result_to_text(result)
            else:
                result = await session.call_tool(tool_name, tool_args)
                tool_output = tool_result_to_text(result)

            messages.append({
                "role": "tool",
                "tool_call_id": tool_call.id,
                "content": tool_output,
            })

    return "I reached the maximum number of tool-calling steps without finishing."


async def main() -> None:
    server_params = StdioServerParameters(
        command="python",
        args=[str(SERVER_FILE)],
    )

    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()

            tools_response = await session.list_tools()
            openai_tools = mcp_tools_to_openai_tools(tools_response.tools)

            print("\nConnected to Google Calendar MCP Server.")
            print("Available MCP tools:")

            for tool in tools_response.tools:
                print(f"- {tool.name}: {tool.description}")

            print("\nTry:")
            print("- What do I have on 2026-05-03?")
            print("- What upcoming events do I have?")
            print("- Am I free on 2026-05-03 from 14:00 to 15:00?")
            print("- Find me a 60-minute free slot on 2026-05-03.")
            print("- Schedule study time on 2026-05-03 from 16:00 to 17:00.")
            print("- Type quit to exit.")

            messages = create_initial_messages()

            while True:
                user_input = input("\nYou: ").strip()

                if user_input.lower() in {"quit", "exit"}:
                    print("Agent: Goodbye.")
                    break

                messages.append({
                    "role": "user",
                    "content": user_input,
                })

                try:
                    answer = await run_agent(
                        session=session,
                        messages=messages,
                        openai_tools=openai_tools,
                    )

                    print(f"\nAgent: {answer}")

                except Exception as error:
                    print(f"\nError: {error}")


if __name__ == "__main__":
    asyncio.run(main())