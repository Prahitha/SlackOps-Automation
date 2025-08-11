"""
Custom Slack Book
"""

import json
import logging
import os
import re
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import gspread
import openai
import pandas as pd
import pytz
import requests
from dateutil import parser
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from kognitos.bdk.api import NounPhrase
from kognitos.bdk.decorators import book, connect, procedure
from requests import HTTPError
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

# Configure logger
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@book(name="Slack", icon="data/icon.svg")
class SlackopsProjectBook:
    """
    A custom Slack BDK book

    Author:
      Prahitha
    """

    def __init__(self):
        """
        Initializes an instance of the class.

        :param self: The instance of the class.
        """
        self._slack_client: Optional[WebClient] = None
        self._token: Optional[str] = None
        self._calendar_service: Optional[build] = None
        self._sheets_service: Optional[build] = None
        self._user_email_cache: Dict[str, str] = {}

    @procedure("to echo a message", connection_required=False)
    def echo_hello_world(self, message: str) -> str:
        """
        Echo a message.

        Args:
            message: The text message to echo.

        Returns:
            The same text message that was provided as input.

        Example 1:
            >>> echo "Hey there!"
        """
        return message

    @connect(noun_phrase="api keys")
    def connect_to_services(self, slack_bot_token: str, google_workspace_key: str):
        """
        Connects to both Slack and Google Workspace services.

        Arguments:
            slack_bot_token: The bot token to be used for connecting to Slack.

        Example:
            >>> connect Slack via some api keys with
            ...     the slack bot token is "xoxb-your-slack-bot-token"
            ...     the google workspace key is "your-google-workspace-key"
        """
        if slack_bot_token:
            try:
                self._slack_client = WebClient(token=slack_bot_token)
                auth_test = self._slack_client.auth_test()
                logger.info(
                    "Successfully connected to Slack workspace: %s", auth_test["team"]
                )
                self._token = slack_bot_token
            except SlackApiError as e:
                logger.error("Failed to connect to Slack: %s", e.response["error"])
                raise ValueError(f"Invalid Slack API key (token): {e.response['error']}")
            except Exception as e:
                logger.error("Unexpected error connecting to Slack: %s", str(e))
                raise ValueError(f"Slack connection failed: {str(e)}")

        try:
            credentials_info = json.loads(google_workspace_key)
            credentials = Credentials.from_authorized_user_info(
                credentials_info,
                scopes=[
                    "https://www.googleapis.com/auth/spreadsheets",
                    "https://www.googleapis.com/auth/drive",
                    "https://www.googleapis.com/auth/calendar",
                ],
            )
            self._calendar_service = build("calendar", "v3", credentials=credentials)
            self._sheets_service = build("sheets", "v4", credentials=credentials)
        except Exception as e:
            logger.error("Error connecting to Google Workspace: %s", str(e))
            raise ValueError(f"Failed to connect to Google Workspace: {str(e)}")

        return "Successfully connected to both Slack and Google Workspace"

    def _get_user_email(self, username: str) -> str:
        """
        Get user email with caching to avoid repeated API calls.
        
        Args:
            username: The username to look up
            
        Returns:
            The email address for the user, or username if not found
        """
        if username in self._user_email_cache:
            return self._user_email_cache[username]
        
        try:
            time.sleep(0.1)
            
            users_response = self._slack_client.users_list()
            user_email = None
            
            for user in users_response["members"]:
                if user.get("name") == username:
                    user_email = user.get("profile", {}).get("email", "")
                    break
            
            self._user_email_cache[username] = user_email if user_email else username
            
            return user_email if user_email else username
            
        except Exception as e:
            logger.warning(f"Could not get email for {username}: {str(e)}")
            self._user_email_cache[username] = username
            return username

    @procedure("to send a (slack message) in *slack*", connection_required=True)
    def send_message_to_channel(
        self,
        channel_name: str,
        slack_message: str,
        schedule_time: Optional[str] = None,
        time_zone: Optional[str] = None,
        username: Optional[str] = None,
        profile_picture_link: Optional[str] = None,
    ) -> str:
        """
        Sends a message to a Slack channel.

        Args:
            channel_name: The channel name (with #) to send the message to.
            slack_message: The text message to send.
            schedule_time: The time to schedule the message to be sent.
            time_zone: The time zone to use for the schedule time.
            username: The username to use for the message.
            profile_picture_link: The link to the profile picture to use for the message.
        Returns:
            A string indicating that the message was sent successfully.

        Example:
            >>> send "Hello world!" in slack with
                    the channel name is "general"
                    the schedule time is "2025-07-17 10:00:00"
                    the time zone is "US/Eastern"
                    the username is "John Doe"
                    the profile picture link is "https://example.com/profile.png"
        """
        if not self._slack_client:
            raise ValueError("Not connected to Slack. Please connect first.")

        if schedule_time:
            dt_naive = datetime.strptime(schedule_time, "%Y-%m-%d %H:%M:%S")
            local_time = pytz.timezone(time_zone)
            dt_local_time = local_time.localize(dt_naive)
            schedule_timestamp = int(dt_local_time.timestamp())
            try:
                result = self._slack_client.chat_scheduleMessage(
                    channel=f"#{channel_name}",
                    text=slack_message,
                    post_at=schedule_timestamp,
                    username=username,
                    icon_url=profile_picture_link,
                )
                logger.info(result)
                return "Message scheduled successfully"
            except SlackApiError as e:
                logger.error(
                    "Error scheduling message to channel %s: %s",
                    channel_name,
                    e.response["error"],
                )
                raise
        else:
            try:
                response = self._slack_client.chat_postMessage(
                    channel=f"#{channel_name}",
                    text=slack_message,
                    username=username,
                    icon_url=profile_picture_link,
                )
                m = response["message"] if "message" in response else response
                return "Message sent successfully"
            except SlackApiError as e:
                logger.error(
                    "Error sending message to channel %s: %s",
                    channel_name,
                    e.response["error"],
                )
                raise

    @procedure("to read some slack messages from *slack*", connection_required=True)
    def read_slack_messages_from_channel(
        self,
        channel_name: str,
        end_time: Optional[str] = None,
        limit: Optional[int] = 10,
        start_time: Optional[str] = None,
        time_zone: Optional[str] = None,
    ) -> List[str]:
        """
        Reads some Slack messages from a channel.

        Args:
            channel_name: The Slack channel name (with #) to read messages from.
            end_time: Only messages before this Unix timestamp will be included in results. Default is the current time.
            limit: The maximum number of messages to read.
            start_time: Only messages after this Unix timestamp will be included in results.
            time_zone: The time zone to use for interpreting start_time and end_time (e.g., "US/Eastern").
        Returns:
            A list of strings representing the messages read from the channel.

        Example 1:
            >>> read some slack messages from slack with
                    the channel name is "general"
                    the end time is "2025-07-17 10:00:00"
                    the limit is 10
                    the start time is "2025-07-17 08:00:00"
                    the time zone is "US/Eastern"
        """
        if not self._slack_client:
            raise ValueError("Not connected to Slack. Please connect first.")

        try:
            start_timestamp = None
            end_timestamp = None

            if start_time:
                if time_zone:
                    dt_naive = datetime.strptime(start_time, "%Y-%m-%d %H:%M:%S")
                    local_time = pytz.timezone(time_zone)
                    dt_local_time = local_time.localize(dt_naive)
                    start_timestamp = int(dt_local_time.timestamp())
                else:
                    dt_naive = datetime.strptime(start_time, "%Y-%m-%d %H:%M:%S")
                    start_timestamp = int(dt_naive.timestamp())

            if end_time:
                if time_zone:
                    dt_naive = datetime.strptime(end_time, "%Y-%m-%d %H:%M:%S")
                    local_time = pytz.timezone(time_zone)
                    dt_local_time = local_time.localize(dt_naive)
                    end_timestamp = int(dt_local_time.timestamp())
                else:
                    dt_naive = datetime.strptime(end_time, "%Y-%m-%d %H:%M:%S")
                    end_timestamp = int(dt_naive.timestamp())

            for result in self._slack_client.conversations_list():
                for channel in result["channels"]:
                    if channel["name"] == channel_name:
                        conversation_id = channel["id"]
                        print(f"Found conversation ID: {conversation_id}")
                        break

            if conversation_id is None:
                print(f"Channel not found.")
            else:
                result = self._slack_client.conversations_history(
                    channel=conversation_id,
                    latest=end_timestamp,
                    limit=limit,
                    oldest=start_timestamp,
                )
                conversation_history = result["messages"]

                def get_username(user_id: str) -> str:
                    response = self._slack_client.users_info(user=user_id)
                    return response["user"]["name"]

                messages_data = []
                seen_messages = set()

                for msg in conversation_history:
                    msg_ts = msg["ts"]

                    if msg_ts in seen_messages:
                        continue

                    seen_messages.add(msg_ts)

                    msg_date = datetime.fromtimestamp(float(msg_ts)).strftime(
                        "%Y-%m-%d %H:%M:%S"
                    )
                    msg_text = msg.get("text", "")
                    if "username" in msg:
                        msg_username = msg["username"]
                    elif "user" in msg:
                        msg_username = get_username(msg["user"])
                    elif "bot_id" in msg:
                        msg_username = "bot"
                    else:
                        msg_username = "unknown"

                    thread_replies = []
                    if msg.get("thread_ts") == msg_ts and msg.get("reply_count", 0) > 0:
                        thread_result = self._slack_client.conversations_replies(
                            channel=conversation_id, ts=msg_ts, limit=limit
                        )
                        seen_replies = set()

                        for reply in thread_result["messages"]:
                            reply_ts = reply["ts"]

                            if reply_ts == msg_ts or reply_ts in seen_replies:
                                continue

                            seen_replies.add(reply_ts)

                            reply_date = datetime.fromtimestamp(
                                float(reply_ts)
                            ).strftime("%Y-%m-%d %H:%M:%S")
                            reply_text = reply.get("text", "")
                            if "username" in reply:
                                reply_username = reply["username"]
                            elif "user" in reply:
                                reply_username = get_username(reply["user"])
                            elif "bot_id" in reply:
                                reply_username = "bot"
                            else:
                                reply_username = "unknown"
                            thread_replies.append(
                                {
                                    "date": reply_date,
                                    "username": reply_username,
                                    "text": reply_text,
                                }
                            )

                    messages_data.append(
                        {
                            "date": msg_date,
                            "username": msg_username,
                            "text": msg_text,
                            "thread_replies": thread_replies,
                        }
                    )

                return messages_data

        except SlackApiError as e:
            logger.error(
                "Error reading messages from channel %s: %s",
                channel_name,
                e.response["error"],
            )
            raise

    @procedure("to search messages", connection_required=True)
    def search_messages_by_keyword(
        self,
        keyword: str,
        user_token: str,
        channel_name: Optional[str] = None,
        count: Optional[int] = 20,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        time_zone: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Searches for messages containing a specific keyword within a specified time period.

        Args:
            keyword: The search term to look for in messages.
            user_token: The user token to use for the search.
            channel: Optional channel to limit search to.
            count: Maximum number of results to return.
            start_time: Only messages after this timestamp will be included (format: "YYYY-MM-DD HH:MM:SS").
            end_time: Only messages before this timestamp will be included (format: "YYYY-MM-DD HH:MM:SS").
            time_zone: The time zone to use for interpreting start_time and end_time (e.g., "US/Eastern").

        Returns:
            A list of dictionaries containing messages matching the search criteria, each with date, username, text, and metadata.

        Example 1:
            >>> search messages with
            ...     the keyword is "invoice"
            ...     the user token is "xoxp-your-user-token"
            ...     the channel name is "general"
            ...     the count is 50
            ...     the start time is "2025-07-21 15:00:00"
            ...     the end time is "2025-07-29 15:00:00"
            ...     the time zone is "US/Eastern"

        Example 2:
            >>> search messages with
            ...     the keyword is "meeting"
            ...     the user token is "xoxp-your-user-token"
            ...     the channel name is "general"
            ...     the count is 20
        """
        if user_token:
            self._slack_client = WebClient(token=user_token)
        else:
            if not self._slack_client:
                raise ValueError("Not connected to Slack. Please connect first.")

        try:
            start_timestamp = None
            end_timestamp = None

            if start_time:
                if time_zone:
                    dt_naive = datetime.strptime(start_time, "%Y-%m-%d %H:%M:%S")
                    local_time = pytz.timezone(time_zone)
                    dt_local_time = local_time.localize(dt_naive)
                    start_timestamp = int(dt_local_time.timestamp())
                else:
                    dt_naive = datetime.strptime(start_time, "%Y-%m-%d %H:%M:%S")
                    start_timestamp = int(dt_naive.timestamp())

            if end_time:
                if time_zone:
                    dt_naive = datetime.strptime(end_time, "%Y-%m-%d %H:%M:%S")
                    local_time = pytz.timezone(time_zone)
                    dt_local_time = local_time.localize(dt_naive)
                    end_timestamp = int(dt_local_time.timestamp())
                else:
                    dt_naive = datetime.strptime(end_time, "%Y-%m-%d %H:%M:%S")
                    end_timestamp = int(dt_naive.timestamp())

            target_channel_id = None
            if channel_name:
                for result in self._slack_client.conversations_list():
                    for channel in result["channels"]:
                        if channel["name"] == channel_name:
                            target_channel_id = channel["id"]
                            break
                    if target_channel_id:
                        break

            query = keyword
            response = self._slack_client.search_messages(query=query, count=count)
            matches = response["messages"]["matches"]

            def get_username(user_id: str) -> str:
                try:
                    user_info = self._slack_client.users_info(user=user_id)
                    return user_info["user"]["name"]
                except Exception:
                    return "unknown"

            messages_data = []
            for msg in matches:
                if (
                    target_channel_id
                    and msg.get("channel", {}).get("id") != target_channel_id
                ):
                    continue

                msg_timestamp = float(msg["ts"])

                if start_timestamp and msg_timestamp < start_timestamp:
                    continue
                if end_timestamp and msg_timestamp > end_timestamp:
                    continue

                msg_date = datetime.fromtimestamp(msg_timestamp).strftime(
                    "%Y-%m-%d %H:%M:%S"
                )
                msg_text = msg.get("text", "")

                if "username" in msg:
                    msg_username = msg["username"]
                elif "user" in msg:
                    msg_username = get_username(msg["user"])
                elif "bot_id" in msg:
                    msg_username = "bot"
                else:
                    msg_username = "unknown"

                thread_replies = []
                try:
                    channel_id = msg.get("channel", {}).get("id")
                    if channel_id:
                        thread_result = self._slack_client.conversations_replies(
                            channel=channel_id, ts=msg["ts"], limit=count
                        )
                        for reply in thread_result["messages"]:
                            if reply["ts"] != msg["ts"]:
                                reply_date = datetime.fromtimestamp(
                                    float(reply["ts"])
                                ).strftime("%Y-%m-%d %H:%M:%S")
                                reply_text = reply.get("text", "")
                                if "username" in reply:
                                    reply_username = reply["username"]
                                elif "user" in reply:
                                    reply_username = get_username(reply["user"])
                                elif "bot_id" in reply:
                                    reply_username = "bot"
                                else:
                                    reply_username = "unknown"
                                thread_replies.append(
                                    {
                                        "date": reply_date,
                                        "username": reply_username,
                                        "text": reply_text,
                                    }
                                )
                except Exception as e:
                    logger.warning(
                        f"Could not get thread replies for message {msg['ts']}: {str(e)}"
                    )

                messages_data.append(
                    {
                        "date": msg_date,
                        "username": msg_username,
                        "text": msg_text,
                        "thread_replies": thread_replies,
                        "channel_name": msg.get("channel", {}).get("name", "unknown"),
                        "permalink": msg.get("permalink", ""),
                    }
                )

            return messages_data

        except SlackApiError as e:
            logger.error("Error searching messages: %s", e.response["error"])
            raise

    @procedure("to list mentions in a slack channel", connection_required=True)
    def list_mentions_in_channel(
        self,
        channel_name: str,
        user_token: str,
        user_mention: str,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        time_zone: Optional[str] = None,
        limit: Optional[int] = 10,
    ) -> List[Dict[str, Any]]:
        """
        Lists messages that mention the bot or a user in a channel.

        Args:
            channel_name: The channel name (with #) to search for mentions.
            user_token: The user token to use for the search.
            user_mention: The user mention to search for (e.g., "@username").
            start_time: Only messages after this timestamp will be included (format: "YYYY-MM-DD HH:MM:SS").
            end_time: Only messages before this timestamp will be included (format: "YYYY-MM-DD HH:MM:SS").
            time_zone: The time zone to use for interpreting start_time and end_time (e.g., "US/Eastern").
            limit: Maximum number of mentions to retrieve.

        Returns:
            List of messages that mention the bot or a user.

        Example:
            >>> list mentions in a slack channel with
            ...     the channel name is "general"
            ...     the user token is "xoxp-your-user-token"
            ...     the user mention is "username"
            ...     the start time is "2025-07-21 15:00:00"
            ...     the end time is "2025-07-29 15:00:00"
            ...     the time zone is "US/Eastern"
        """
        if user_token:
            self._slack_client = WebClient(token=user_token)
        else:
            if not self._slack_client:
                raise ValueError("Not connected to Slack. Please connect first.")

        try:
            start_timestamp = None
            end_timestamp = None

            if start_time:
                if time_zone:
                    dt_naive = datetime.strptime(start_time, "%Y-%m-%d %H:%M:%S")
                    local_time = pytz.timezone(time_zone)
                    dt_local_time = local_time.localize(dt_naive)
                    start_timestamp = int(dt_local_time.timestamp())
                else:
                    dt_naive = datetime.strptime(start_time, "%Y-%m-%d %H:%M:%S")
                    start_timestamp = int(dt_naive.timestamp())

            if end_time:
                if time_zone:
                    dt_naive = datetime.strptime(end_time, "%Y-%m-%d %H:%M:%S")
                    local_time = pytz.timezone(time_zone)
                    dt_local_time = local_time.localize(dt_naive)
                    end_timestamp = int(dt_local_time.timestamp())
                else:
                    dt_naive = datetime.strptime(end_time, "%Y-%m-%d %H:%M:%S")
                    end_timestamp = int(dt_naive.timestamp())

            target_channel_id = None
            for result in self._slack_client.conversations_list():
                for channel in result["channels"]:
                    if channel["name"] == channel_name:
                        target_channel_id = channel["id"]
                        break
                if target_channel_id:
                    break

            target_user_id = None
            try:
                for result in self._slack_client.users_list():
                    for user in result["members"]:
                        if (
                            user.get("name") == user_mention
                            or user.get("real_name") == user_mention
                        ):
                            target_user_id = user["id"]
                            break
                    if target_user_id:
                        break

                if not target_user_id:
                    raise ValueError(f"User '{user_mention}' not found in workspace")

            except SlackApiError as e:
                raise ValueError(
                    f"Error finding user '{user_mention}': {e.response['error']}"
                )

            response = self._slack_client.search_messages(
                query=f"<@{target_user_id}>", count=limit
            )
            matches = response["messages"]["matches"]

            mentions = []
            for msg in matches:
                if (
                    target_channel_id
                    and msg.get("channel", {}).get("id") != target_channel_id
                ):
                    continue

                msg_timestamp = float(msg["ts"])
                msg_datetime = datetime.fromtimestamp(msg_timestamp)

                if time_zone:
                    utc_datetime = datetime.utcfromtimestamp(msg_timestamp)
                    utc_datetime = utc_datetime.replace(tzinfo=pytz.UTC)
                    target_tz = pytz.timezone(time_zone)
                    msg_datetime_tz = utc_datetime.astimezone(target_tz)
                    formatted_date = msg_datetime_tz.strftime("%Y-%m-%d %H:%M:%S")
                else:
                    formatted_date = msg_datetime.strftime("%Y-%m-%d %H:%M:%S")

                if (
                    start_timestamp
                    and msg_datetime > datetime.fromtimestamp(start_timestamp)
                    and end_timestamp
                    and datetime.fromtimestamp(end_timestamp) < msg_datetime
                ):
                    thread_replies = []
                    if (
                        msg.get("thread_ts") == msg["ts"]
                        and msg.get("reply_count", 0) > 0
                    ):
                        try:
                            channel_id = msg.get("channel", {}).get("id")
                            if channel_id:
                                thread_result = (
                                    self._slack_client.conversations_replies(
                                        channel=channel_id, ts=msg["ts"], limit=limit
                                    )
                                )
                                for reply in thread_result["messages"]:
                                    if reply["ts"] != msg["ts"]:
                                        reply_timestamp = float(reply["ts"])
                                        reply_datetime = datetime.fromtimestamp(
                                            reply_timestamp
                                        )

                                        if time_zone:
                                            utc_reply_datetime = (
                                                datetime.utcfromtimestamp(
                                                    reply_timestamp
                                                )
                                            )
                                            utc_reply_datetime = (
                                                utc_reply_datetime.replace(
                                                    tzinfo=pytz.UTC
                                                )
                                            )
                                            target_tz = pytz.timezone(time_zone)
                                            reply_datetime_tz = (
                                                utc_reply_datetime.astimezone(target_tz)
                                            )
                                            reply_formatted_date = (
                                                reply_datetime_tz.strftime(
                                                    "%Y-%m-%d %H:%M:%S"
                                                )
                                            )
                                        else:
                                            reply_formatted_date = (
                                                reply_datetime.strftime(
                                                    "%Y-%m-%d %H:%M:%S"
                                                )
                                            )

                                        reply_text = reply.get("text", "")
                                        if "username" in reply:
                                            reply_username = reply["username"]
                                        elif "user" in reply:
                                            try:
                                                user_info = (
                                                    self._slack_client.users_info(
                                                        user=reply["user"]
                                                    )
                                                )
                                                reply_username = user_info["user"][
                                                    "name"
                                                ]
                                            except Exception:
                                                reply_username = "unknown"
                                        elif "bot_id" in reply:
                                            reply_username = "bot"
                                        else:
                                            reply_username = "unknown"

                                        thread_replies.append(
                                            {
                                                "date": reply_formatted_date,
                                                "username": reply_username,
                                                "text": reply_text,
                                            }
                                        )
                        except Exception as e:
                            logger.warning(
                                f"Could not get thread replies for message {msg['ts']}: {str(e)}"
                            )

                    mentions.append(
                        {
                            "date": formatted_date,
                            "username": msg.get("username", "unknown"),
                            "text": msg.get("text", ""),
                            "channel": channel_name,
                            "timestamp": msg["ts"],
                            "timezone": time_zone if time_zone else "UTC",
                            "thread_replies": thread_replies,
                        }
                    )

            return mentions

        except SlackApiError as e:
            logger.error(
                "Error listing mentions in channel %s: %s",
                channel_name,
                e.response["error"],
            )
            raise

    @procedure("to generate a summary of a slack channel", connection_required=True)
    def generate_ai_summary(
        self,
        channel_name: str,
        start_time: str,
        end_time: str,
        summary_type: str = "general",
        openai_api_key: Optional[str] = None,
        time_zone: Optional[str] = None,
    ) -> str:
        """
        Generates an AI-powered summary of messages from a channel using OpenAI.

        Args:
            channel_name: The channel name to summarize.
            start_time: Start time for the period (format: "YYYY-MM-DD HH:MM:SS").
            end_time: End time for the period (format: "YYYY-MM-DD HH:MM:SS").
            summary_type: Type of summary to generate (general, action_items, accomplishments).
            openai_api_key: OpenAI API key for summarization.
            time_zone: Timezone for interpreting the time range.

        Returns:
            AI-generated summary of the messages.

        Example:
            >>> generate a summary of a slack channel with
            ...     the channel name is "general"
            ...     the start time is "2025-01-01 00:00:00"
            ...     the end time is "2025-07-29 23:59:59"
            ...     the summary type is "action_items"
            ...     the openai api key is "sk-..."
            ...     the time zone is "US/Eastern"
        """
        if not openai_api_key:
            raise ValueError("OpenAI API key is required for AI summarization.")

        if not self._slack_client:
            raise ValueError("Not connected to Slack. Please connect first.")

        try:
            messages = self.read_slack_messages_from_channel(
                channel_name=channel_name,
                start_time=start_time,
                end_time=end_time,
                time_zone=time_zone,
            )

            if not messages:
                return f"No messages found in {channel_name} for the specified time period to summarize."

            message_texts = []
            for msg in messages:
                message_texts.append(
                    f"[{msg['date']}] {msg['username']}: {msg['text']}, thread replies: {msg['thread_replies']}"
                )

            combined_text = "\n".join(message_texts)

            openai.api_key = openai_api_key

            if summary_type == "action_items":
                prompt = f"""Analyze the following Slack messages from #{channel_name} and extract action items, tasks, and to-dos. 
                Focus on items that need follow-up or completion. Format as a clear list with priorities.

                Messages:
                {combined_text}

                Please provide:
                1. Action items with deadlines if mentioned
                2. Tasks that need follow-up
                3. Priority levels (High/Medium/Low)
                4. Responsible parties if mentioned
                5. Due dates if specified. If it's a high priority task, set the due date to today. If it's a medium priority task, set the due date to 3 days from today. If it's a low priority task, set the due date to 1 week from today.

                Each item should be strictly in the following format. The date should be in the format YYYY-MM-DD. Always make sure to include all the fields in square brackets, especially the Task field:
                [ItemID] [Date] [Task] [Members Involved] [Status] [Priority] [Due Date] [Review Date]
                """
            elif summary_type == "accomplishments":
                prompt = f"""Analyze the following Slack messages from #{channel_name} and identify accomplishments, completed tasks, 
                and achievements. Focus on positive outcomes and completed work.

                Messages:
                {combined_text}

                Please provide:
                1. Completed tasks and achievements
                2. Milestones reached
                3. Success metrics if mentioned
                4. Team accomplishments
                5. Progress made on ongoing projects
                """
            else:
                prompt = f"""Analyze the following Slack messages from #{channel_name} and provide a comprehensive summary.

                Messages:
                {combined_text}

                Please provide:
                1. Key topics discussed
                2. Important decisions made
                3. Action items and follow-ups needed
                4. Team accomplishments
                5. Any issues or blockers mentioned
                6. Overall sentiment and engagement level
                """

            openai_client = openai.OpenAI(api_key=openai_api_key)
            response = openai_client.chat.completions.create(
                model="gpt-4",
                messages=[
                    {
                        "role": "system",
                        "content": "You are a helpful assistant that summarizes Slack conversations professionally and concisely. Focus on actionable insights and key takeaways.",
                    },
                    {"role": "user", "content": prompt},
                ],
                max_tokens=1000,
                temperature=0.1,
            )

            summary_content = response.choices[0].message.content

            if summary_type in ["general", "accomplishments"] and self._slack_client:
                try:
                    summary_header = (
                        f"{summary_type.title()} Summary for #{channel_name}\n"
                    )
                    summary_header += f"Period: {start_time} to {end_time}\n\n"

                    full_message = summary_header + summary_content

                    if len(full_message) > 3000:
                        self._slack_client.chat_postMessage(
                            channel=f"#{channel_name}",
                            text=summary_header,
                            unfurl_links=False,
                        )

                        chunks = [
                            summary_content[i : i + 3000]
                            for i in range(0, len(summary_content), 3000)
                        ]
                        for i, chunk in enumerate(chunks):
                            chunk_header = (
                                f"Part {i+1}/{len(chunks)}:\n"
                                if len(chunks) > 1
                                else ""
                            )
                            self._slack_client.chat_postMessage(
                                channel=f"#{channel_name}",
                                text=chunk_header + chunk,
                                unfurl_links=False,
                            )
                    else:
                        self._slack_client.chat_postMessage(
                            channel=f"#{channel_name}",
                            text=full_message,
                            unfurl_links=False,
                        )

                    logger.info(f"Summary posted to #{channel_name}")

                except Exception as e:
                    logger.error(f"Error posting summary to Slack: {str(e)}")

            return summary_content

        except Exception as e:
            logger.error("Error generating AI summary: %s", str(e))
            raise

    @procedure("to flag threads in a slack channel", connection_required=True)
    def detect_threads_needing_attention(
        self,
        channel_name: str,
        user_token: str,
        keyword_list: Optional[List[str]] = None,
        hours_threshold: Optional[float] = 4,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        time_zone: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Detects threads that may need attention based on keywords and response time.

        Args:
            channel_name: The channel name to check.
            user_token: The user token to use for the search.
            keyword_list: List of keywords that indicate need for attention.
            hours_threshold: Hours after which a thread is considered needing attention.
            start_time: Start time for the period (format: "YYYY-MM-DD HH:MM:SS").
            end_time: End time for the period (format: "YYYY-MM-DD HH:MM:SS").
            time_zone: The time zone to use for interpreting start_time and end_time (e.g., "US/Eastern").

        Returns:
            List of threads that need attention.

        Example:
            >>> flag threads in a slack channel with
            ...     the channel name is "general"
            ...     the user token is "xoxp-your-user-token"
            ...     the keyword list is ["stuck", "priority", "urgent", "important", "help", "question", "bug", "issue", "problem", "pending", "waiting", "waiting for", "waiting on", "waiting for response", "waiting for approval", "waiting for feedback", "waiting for confirmation", "waiting for review", "waiting for approval", "waiting for feedback", "waiting for confirmation", "waiting for review", "waiting for response", "waiting for approval", "waiting for feedback", "waiting for confirmation", "waiting for review"]
            ...     the hours threshold is 4
            ...     the start time is "2025-07-21 15:00:00"
            ...     the end time is "2025-07-29 15:00:00"
            ...     the time zone is "US/Eastern"
        """
        if user_token:
            self._slack_client = WebClient(token=user_token)
        else:
            if not self._slack_client:
                raise ValueError("Not connected to Slack. Please connect first.")

        if keyword_list is None:
            keyword_list = [
                "issue",
                "stuck",
                "priority",
                "urgent",
                "important",
                "help",
                "question",
                "bug",
                "problem",
                "pending",
                "waiting",
            ]

        try:
            recent_messages = []
            for keyword in keyword_list:
                keyword_results = self.search_messages_by_keyword(
                    keyword=keyword,
                    user_token=user_token,
                    channel_name=channel_name,
                    start_time=start_time,
                    end_time=end_time,
                    time_zone=time_zone,
                )
                recent_messages.extend(keyword_results)
            logger.info(f"Found {len(recent_messages)} messages")
            logger.info(f"Recent messages: {recent_messages}")

            threads_needing_attention = []
            if time_zone:
                current_time = datetime.now()
                local_time = pytz.timezone(time_zone)
                current_local_time = local_time.localize(current_time)
                current_timestamp = int(current_local_time.timestamp())
            else:
                current_time = datetime.now()
                current_timestamp = int(current_time.timestamp())

            for msg in recent_messages:
                message_time = datetime.strptime(msg["date"], "%Y-%m-%d %H:%M:%S")
                message_timestamp = int(message_time.timestamp())

                if time_zone:
                    local_time = pytz.timezone(time_zone)
                    message_local_time = local_time.localize(message_time)
                    message_timestamp = int(message_local_time.timestamp())

                hours_since_message = (current_timestamp - message_timestamp) / 3600

                if hours_since_message > hours_threshold:
                    tagged_users = []

                    if "text" in msg:
                        user_mentions = re.findall(r"<@([A-Z0-9]+)>", msg["text"])
                        for user_id in user_mentions:
                            try:
                                user_info = self._slack_client.users_info(user=user_id)
                                tagged_users.append(
                                    {
                                        "user_id": user_id,
                                        "username": user_info["user"]["name"],
                                    }
                                )
                            except Exception as e:
                                logger.warning(
                                    f"Could not get user info for {user_id}: {str(e)}"
                                )
                                tagged_users.append(
                                    {"user_id": user_id, "username": "unknown"}
                                )

                    if "thread_replies" in msg and msg["thread_replies"]:
                        for reply in msg["thread_replies"]:
                            if "text" in reply:
                                reply_user_mentions = re.findall(
                                    r"<@([A-Z0-9]+)>", reply["text"]
                                )
                                for user_id in reply_user_mentions:
                                    if not any(
                                        tagged["user_id"] == user_id
                                        for tagged in tagged_users
                                    ):
                                        try:
                                            user_info = self._slack_client.users_info(
                                                user=user_id
                                            )
                                            tagged_users.append(
                                                {
                                                    "user_id": user_id,
                                                    "username": user_info["user"][
                                                        "name"
                                                    ],
                                                }
                                            )
                                        except Exception as e:
                                            logger.warning(
                                                f"Could not get user info for {user_id}: {str(e)}"
                                            )
                                            tagged_users.append(
                                                {
                                                    "user_id": user_id,
                                                    "username": "unknown",
                                                }
                                            )

                    user_profile_pic = ""
                    try:
                        if "user" in msg:
                            user_info = self._slack_client.users_info(user=msg["user"])
                            user_profile_pic = (
                                user_info["user"].get("profile", {}).get("image_72", "")
                            )
                        elif "username" in msg and msg["username"] != "unknown":
                            try:
                                users_response = self._slack_client.users_list()
                                for user in users_response["members"]:
                                    if user.get("name") == msg["username"]:
                                        user_profile_pic = user.get("profile", {}).get(
                                            "image_72", ""
                                        )
                                        break
                            except Exception:
                                pass
                    except Exception as e:
                        logger.warning(
                            f"Could not get profile picture for user: {str(e)}"
                        )

                    message_ts = (
                        msg.get("ts")
                        or msg.get("timestamp")
                        or msg.get("message_ts", "")
                    )

                    if not message_ts and msg.get("permalink"):
                        permalink_match = re.search(
                            r"thread_ts=(\d+\.\d+)", msg.get("permalink", "")
                        )
                        if permalink_match:
                            message_ts = permalink_match.group(1)
                            logger.info(
                                f"Extracted timestamp from permalink: {message_ts}"
                            )

                    threads_needing_attention.append(
                        {
                            "message": msg,
                            "hours_since_posted": hours_since_message,
                            "keywords_found": [
                                k for k in keyword_list if k in msg["text"].lower()
                            ],
                            "needs_attention": True,
                            "message_ts": message_ts,
                            "username": msg.get("username", "unknown"),
                            "user_profile_pic": user_profile_pic,
                            "tagged_users": tagged_users,
                        }
                    )

                    logger.info(
                        f"Storing message timestamp: {message_ts} for message: {msg.get('text', '')[:50]}..."
                    )

            return threads_needing_attention

        except Exception as e:
            logger.error("Error detecting threads needing attention: %s", str(e))
            raise

    @procedure("to send a follow up message", connection_required=True)
    def send_automated_follow_up(
        self,
        channel_name: str,
        message_template: str,
        user_token: str,
        keyword_list: Optional[List[str]] = None,
        hours_threshold: Optional[int] = 24,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        time_zone: Optional[str] = None,
    ) -> str:
        """
        Sends an automated follow-up message for threads needing attention.

        Args:
            channel_name: The channel name to check.
            message_template: Template message to send.
            user_token: The user token to use for the search.
            keyword_list: List of keywords that indicate need for attention.
            hours_threshold: Hours after which a thread is considered needing attention.
            start_time: Start time for the period (format: "YYYY-MM-DD HH:MM:SS").
            end_time: End time for the period (format: "YYYY-MM-DD HH:MM:SS").
            time_zone: The time zone to use for interpreting start_time and end_time (e.g., "US/Eastern").

        Returns:
            Confirmation message.

        Example:
            >>> send a follow up message with
            ...     the channel name is "support"
            ...     the message template is "Any updates on this issue?"
            ...     the user token is "xoxp-your-user-token"
            ...     the keyword list is ["stuck", "priority", "urgent", "important", "help", "question", "bug", "issue", "problem", "pending", "waiting"]
            ...     the hours threshold is 24
            ...     the start time is "2025-07-28 10:00:00"
            ...     the end time is "2025-07-29 10:00:00"
            ...     the time zone is "US/Eastern"
        """
        original_slack_client = self._slack_client
        
        if not original_slack_client:
            raise ValueError("Not connected to Slack bot. Please connect first.")
        
        try:
            user_slack_client = WebClient(token=user_token)
            
            threads_needing_attention = self.detect_threads_needing_attention(
                channel_name=channel_name,
                user_token=user_token,
                keyword_list=keyword_list,
                hours_threshold=hours_threshold,
                start_time=start_time,
                end_time=end_time,
                time_zone=time_zone,
            )

            if threads_needing_attention:
                self._slack_client = original_slack_client
                
                conversation_id = None
                for result in self._slack_client.conversations_list():
                    for channel in result["channels"]:
                        if channel["name"] == channel_name:
                            conversation_id = channel["id"]
                            break
                    if conversation_id:
                        break

                if not conversation_id:
                    raise ValueError(f"Channel '{channel_name}' not found.")

                responses_sent = []
                processed_threads = set()

                for thread in threads_needing_attention:
                    try:
                        username = thread["username"]
                        tagged_users = thread.get("tagged_users", [])
                        message_ts = thread.get("message_ts", "")

                        if message_ts in processed_threads:
                            logger.info(f"Skipping duplicate thread: {message_ts}")
                            continue

                        processed_threads.add(message_ts)

                        if tagged_users:
                            tagged_mentions = " ".join(
                                [f"<@{user['user_id']}>" for user in tagged_users]
                            )
                            follow_up_message = (
                                f"Hey {tagged_mentions}, {message_template}\n\n"
                            )
                        else:
                            try:
                                user_slack_client = WebClient(token=user_token)
                                users_response = user_slack_client.users_list()
                                user_id = None
                                for user in users_response["members"]:
                                    if user.get("name") == username:
                                        user_id = user["id"]
                                        break

                                if user_id:
                                    follow_up_message = (
                                        f"Hey <@{user_id}>, {message_template}\n\n"
                                    )
                                else:
                                    follow_up_message = (
                                        f"Hey @{username}, {message_template}\n\n"
                                    )
                            except Exception as e:
                                logger.warning(
                                    f"Could not find user ID for {username}: {str(e)}"
                                )
                                follow_up_message = (
                                    f"Hey @{username}, {message_template}\n\n"
                                )

                        logger.info(f"Thread timestamp: {message_ts}")

                        message_params = {
                            "channel": conversation_id,
                            "text": follow_up_message,
                            "thread_ts": message_ts,
                        }

                        result = self._slack_client.chat_postMessage(**message_params)

                        responses_sent.append(
                            {
                                "thread_ts": message_ts,
                                "username": username,
                                "tagged_users": [
                                    user["username"] for user in tagged_users
                                ],
                            }
                        )

                    except Exception as e:
                        logger.error(
                            f"Error sending follow-up to thread {thread.get('message_ts', 'unknown')}: {str(e)}"
                        )
                        continue

                return f"Follow-up messages sent to {len(responses_sent)} threads in {channel_name}. Found {len(threads_needing_attention)} threads needing attention."
            else:
                return f"No follow-up needed. No threads requiring attention found in {channel_name}."

        except Exception as e:
            logger.error("Error sending automated follow-up: %s", str(e))
            raise
        finally:
            self._slack_client = original_slack_client

    @procedure("to update google task tracker sheet", connection_required=True)
    def update_google_task_tracker_sheet(
        self,
        spreadsheet_id: str,
        channel_name: str,
        start_time: str,
        end_time: str,
        openai_api_key: str,
        time_zone: str = "UTC",
    ) -> str:
        """
        Updates a Google Sheet with a weekly summary of channel activity.

        Args:
            spreadsheet_id: The Google Sheets spreadsheet ID.
            channel_name: The channel name to summarize.
            start_time: Start time for the period.
            end_time: End time for the period.
            openai_api_key: OpenAI API key for summarization.
            time_zone: Timezone for the time range.
        Returns:
            Confirmation message.

        Example:
            >>> update google task tracker sheet with
            ...     the spreadsheet id is "1ABC123..."
            ...     the channel name is "#general"
            ...     the start time is "2025-01-01 00:00:00"
            ...     the end time is "2025-01-07 23:59:59"
            ...     the openai api key is "sk-..."
            ...     the time zone is "US/Eastern"
        """
        if not self._sheets_service:
            raise ValueError("Not connected to Google Workspace. Please connect first.")

        try:
            messages = self.read_slack_messages_from_channel(
                channel_name=channel_name,
                start_time=start_time,
                end_time=end_time,
                time_zone=time_zone,
            )

            if not messages:
                return f"No messages found in {channel_name} for the specified time period."

            ai_summary = self.generate_ai_summary(
                channel_name=channel_name,
                start_time=start_time,
                end_time=end_time,
                summary_type="action_items",
                openai_api_key=openai_api_key,
                time_zone=time_zone,
            )

            logger.info(f"AI summary: {ai_summary}")

            structured_data = self._parse_ai_summary_to_csv(
                ai_summary, channel_name, start_time, end_time, messages
            )

            logger.info(f"Structured data: {structured_data}")

            start_date = datetime.strptime(start_time, "%Y-%m-%d %H:%M:%S").date()
            days_since_monday = start_date.weekday()
            week_start = start_date - timedelta(days=days_since_monday)
            week_name = f"Week_{week_start.strftime('%Y_%m_%d')}"
            logger.info(f"Using sheet name: {week_name} (week starting Monday)")

            previous_week_start = week_start - timedelta(days=7)
            previous_week_name = f"Week_{previous_week_start.strftime('%Y_%m_%d')}"
            logger.info(f"Previous week sheet name: {previous_week_name}")
            
            encoded_week_name = quote(week_name, safe='')
            encoded_previous_week_name = quote(previous_week_name, safe='')

            try:
                spreadsheet_info = (
                    self._sheets_service.spreadsheets()
                    .get(spreadsheetId=spreadsheet_id)
                    .execute()
                )

                existing_sheets = [
                    sheet["properties"]["title"] for sheet in spreadsheet_info["sheets"]
                ]
                logger.info(f"Existing sheets: {existing_sheets}")
                logger.info(f"Looking for sheet: {week_name}")

                if week_name not in existing_sheets:
                    requests = [
                        {
                            "addSheet": {
                                "properties": {
                                    "title": week_name,
                                    "gridProperties": {
                                        "rowCount": 1000,
                                        "columnCount": 10,
                                    },
                                }
                            }
                        }
                    ]
                    self._sheets_service.spreadsheets().batchUpdate(
                        spreadsheetId=spreadsheet_id, body={"requests": requests}
                    ).execute()

            except HttpError as e:
                logger.error(f"Error accessing spreadsheet: {e}")
                raise

            try:
                try:
                    previous_week_data = (
                        self._sheets_service.spreadsheets()
                        .values()
                        .get(
                            spreadsheetId=spreadsheet_id, 
                            range=f"'{previous_week_name}'!A:I"
                        )
                        .execute()
                    )
                except HttpError as e:
                    if "Unable to parse range" in str(e):
                        previous_week_data = (
                            self._sheets_service.spreadsheets()
                            .values()
                            .get(
                                spreadsheetId=spreadsheet_id, 
                                range=f"'{encoded_previous_week_name}'!A:I"
                            )
                            .execute()
                        )
                    else:
                        raise e

                if (
                    previous_week_data.get("values")
                    and len(previous_week_data["values"]) > 1
                ):
                    incomplete_tasks = []
                    for row in previous_week_data["values"][1:]:
                        if row and len(row) >= 6:
                            status = row[5] if len(row) > 5 else ""
                            task = row[2] if len(row) > 2 else ""

                            if (
                                status.lower() not in ["completed", "done", "finished"]
                                and task
                            ):
                                incomplete_tasks.append(
                                    {
                                        "ItemID": row[0] if len(row) > 0 else "",
                                        "Date": datetime.now().strftime("%Y-%m-%d"),
                                        "Task": task,
                                        "Members Involved": (
                                            row[3] if len(row) > 3 else ""
                                        ),
                                        "Member Emails": row[4] if len(row) > 4 else "",
                                        "Status": "In Progress",
                                        "Priority": (
                                            row[6] if len(row) > 6 else "Medium"
                                        ),
                                        "Due Date": row[7] if len(row) > 7 else "",
                                        "Review Date": row[8] if len(row) > 8 else "",
                                    }
                                )

                    if incomplete_tasks:
                        logger.info(
                            f"Found {len(incomplete_tasks)} incomplete tasks from previous week"
                        )
                        structured_data.extend(incomplete_tasks)
                    else:
                        logger.info("No incomplete tasks found in previous week")

            except HttpError as e:
                logger.info(f"Previous week sheet not found or error accessing: {e}")

            headers = [
                "ItemID",
                "Date",
                "Task",
                "Members Involved",
                "Member Emails",
                "Status",
                "Priority",
                "Due Date",
                "Review Date",
            ]

            try:
                existing_headers = (
                    self._sheets_service.spreadsheets()
                    .values()
                    .get(spreadsheetId=spreadsheet_id, range=f"'{week_name}'!A1:I1")
                    .execute()
                )

                if not existing_headers.get("values") or not existing_headers["values"]:
                    self._sheets_service.spreadsheets().values().update(
                        spreadsheetId=spreadsheet_id,
                        range=f"'{week_name}'!A1:I1",
                        valueInputOption="RAW",
                        body={"values": [headers]},
                    ).execute()
            except HttpError:
                self._sheets_service.spreadsheets().values().update(
                    spreadsheetId=spreadsheet_id,
                    range=f"'{week_name}'!A1:I1",
                    valueInputOption="RAW",
                    body={"values": [headers]},
                ).execute()

            if structured_data:
                try:
                    all_data = (
                        self._sheets_service.spreadsheets()
                        .values()
                        .get(spreadsheetId=spreadsheet_id, range=f"'{week_name}'!A:I")
                        .execute()
                    )

                    existing_tasks = set()
                    max_item_id = 0

                    if all_data.get("values") and len(all_data["values"]) > 1:
                        for row in all_data["values"][1:]:
                            if row and len(row) >= 3:
                                item_id = row[0]
                                task = row[2] if len(row) > 2 else ""

                                if task:
                                    existing_tasks.add(task.strip().lower())

                                if item_id.startswith("ITEM_"):
                                    try:
                                        item_num = int(item_id.split("_")[1])
                                        max_item_id = max(max_item_id, item_num)
                                    except (ValueError, IndexError):
                                        continue

                        next_row = len(all_data["values"]) + 1
                    else:
                        next_row = 2

                    filtered_structured_data = []
                    for item in structured_data:
                        task_lower = item.get("Task", "").strip().lower()
                        if task_lower and task_lower not in existing_tasks:
                            filtered_structured_data.append(item)
                        else:
                            logger.info(
                                f"Skipping duplicate task: {item.get('Task', '')}"
                            )

                    for i, item in enumerate(filtered_structured_data):
                        new_item_id = max_item_id + i + 1
                        item["ItemID"] = f"ITEM_{new_item_id:03d}"

                    structured_data = filtered_structured_data

                except HttpError:
                    next_row = 2

                data_rows = []
                for item in structured_data:
                    data_rows.append(
                        [
                            item.get("ItemID", ""),
                            item.get("Date", ""),
                            item.get("Task", ""),
                            item.get("Members Involved", ""),
                            item.get("Member Emails", ""),
                            item.get("Status", "In Progress"),
                            item.get("Priority", "Medium"),
                            item.get("Due Date", ""),
                            item.get("Review Date", ""),
                        ]
                    )

                data_range = f"'{week_name}'!A{next_row}:I{next_row + len(data_rows) - 1}"
                self._sheets_service.spreadsheets().values().update(
                    spreadsheetId=spreadsheet_id,
                    range=data_range,
                    valueInputOption="RAW",
                    body={"values": data_rows},
                ).execute()

            success_message = f"Successfully updated Google Sheet with {len(structured_data)} items for {week_name}"

            if self._slack_client and channel_name:
                try:
                    slack_message = f"Task Tracker Updated\n\n"
                    slack_message += f"Tasks Added: {len(structured_data)} items"

                    self.send_message_to_channel(channel_name, slack_message)
                    logger.info(f"Success message sent to #{channel_name}")

                except Exception as e:
                    logger.error(f"Error sending success message to Slack: {str(e)}")

            return success_message

        except Exception as e:
            logger.error("Error updating Google Sheet: %s", str(e))
            raise

    def _parse_ai_summary_to_csv(
        self,
        ai_summary: str,
        channel_name: str,
        start_time: str,
        end_time: str,
        messages: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """
        Parses AI summary into structured CSV format.
        """
        structured_items = []

        lines = ai_summary.split("\n")
        item_id = 1

        for line in lines:
            if "[" in line and "]" in line and ("[" in line.strip() or line.strip().startswith("[")):
                try:
                    cleaned_line = re.sub(r'^\d+\.\s*', '', line.strip())
                    
                    bracket_parts = re.findall(r'\[([^\]]*)\]', cleaned_line)
                    
                    if len(bracket_parts) >= 8:
                        itemid = bracket_parts[0].strip()
                        date = bracket_parts[1].strip()
                        task = bracket_parts[2].strip()
                        members_involved = bracket_parts[3].strip()
                        status = bracket_parts[4].strip()
                        priority = bracket_parts[5].strip()
                        due_date = bracket_parts[6].strip()
                        review_date = bracket_parts[7].strip()
                        
                        if itemid.isdigit():
                            itemid = f"ITEM_{itemid.zfill(3)}"
                        elif not itemid.startswith("ITEM_"):
                            itemid = f"ITEM_{item_id:03d}"
                        
                        if not date:
                            date = datetime.now().strftime("%Y-%m-%d")
                        
                        if not status:
                            status = "In Progress"
                        
                        if not priority:
                            priority = "Medium"

                    if not review_date and due_date:
                        try:
                            due_datetime = datetime.strptime(due_date, "%Y-%m-%d")
                            today = datetime.now().date()
                            days_until_due = (due_datetime.date() - today).days

                            if days_until_due <= 2:
                                review_date = due_date
                            else:
                                review_date = (
                                    due_datetime - timedelta(days=2)
                                ).strftime("%Y-%m-%d")
                        except ValueError:
                            review_date = (datetime.now() + timedelta(days=7)).strftime(
                                "%Y-%m-%d"
                            )
                    elif not review_date:
                        review_date = (datetime.now() + timedelta(days=7)).strftime(
                            "%Y-%m-%d"
                        )

                    thread_participants = set()

                    for msg in messages:
                        if msg.get("username") and msg["username"] != "unknown":
                            thread_participants.add(msg["username"])

                        if msg.get("thread_replies"):
                            for reply in msg["thread_replies"]:
                                if (
                                    reply.get("username")
                                    and reply["username"] != "unknown"
                                ):
                                    thread_participants.add(reply["username"])

                    if members_involved:
                        members_involved = re.sub(
                            r"@([A-Z0-9]+)", r"\1", members_involved
                        )
                        members_involved = re.sub(
                            r"<@([A-Z0-9]+)>", r"\1", members_involved
                        )

                        member_list = []
                        for member in members_involved.split(","):
                            member = member.strip()
                            if member.startswith("U") and len(member) == 11:
                                try:
                                    user_info = self._slack_client.users_info(
                                        user=member
                                    )
                                    member_list.append(user_info["user"]["name"])
                                except Exception as e:
                                    logger.warning(
                                        f"Could not get username for {member}: {str(e)}"
                                    )
                                    member_list.append(member)
                            else:
                                member_list.append(member)

                        thread_participants.update(member_list)

                    unique_participants = list(set(thread_participants))
                    unique_participants.sort()
                    
                    member_emails = []
                    for participant in unique_participants:
                        email = self._get_user_email(participant)
                        member_emails.append(email)
                    
                    unique_emails = list(set(member_emails))
                    unique_emails.sort()

                    members_involved = (
                        ", ".join(unique_participants)
                        if unique_participants
                        else "TBD"
                    )
                    member_emails_str = (
                        ", ".join(unique_emails) if unique_emails else "TBD"
                    )

                    structured_items.append(
                        {
                            "ItemID": (
                                f"ITEM_{itemid.zfill(3)}"
                                if itemid.isdigit()
                                else itemid
                            ),
                            "Date": date,
                            "Task": task,
                            "Members Involved": members_involved,
                            "Member Emails": member_emails_str,
                            "Status": status,
                            "Priority": priority,
                            "Due Date": due_date,
                            "Review Date": review_date,
                        }
                    )
                    item_id += 1

                except Exception as e:
                    logger.warning(f"Error parsing line: {line}. Error: {str(e)}")
                    continue

        return structured_items

    @procedure("to review tasks in a google sheet", connection_required=True)
    def review_tasks_in_google_sheet(
        self,
        spreadsheet_id: str,
        task_type: str = "overdue",
        channel_name: str = None,
        meeting_duration: int = 60,
        meeting_date: str = None,
        time_zone: str = "US/Eastern",
        meeting: bool = True,
    ) -> List[Dict[str, Any]]:
        """
        Checks for overdue or review tasks in the current week's sheet of the Google Sheet and optionally schedules a meeting.

        Args:
            spreadsheet_id: The Google Sheets spreadsheet ID.
            task_type: Type of tasks to check - "overdue" (compares with due date) or "review" (compares with review date).
            channel_name: Optional channel name to post results to.
            meeting_duration: Duration of the meeting in minutes (default: 60).
            meeting_date: Date for the meeting (format: "YYYY-MM-DD"). If not provided, uses today.
            time_zone: Time zone for the meeting (default: "US/Eastern").
            meeting: Whether to create a meeting (default: True).
        Returns:
            List of overdue or review tasks.

        Example:
            >>> review tasks in a google sheet with
            ...     the spreadsheet id is "1ABC123..."
            ...     the task type is "overdue"
            ...     the channel name is "support"
            ...     the meeting duration is 60
            ...     the meeting date is "2025-08-01"
            ...     the time zone is "US/Eastern"
            ...     the meeting is True
        """
        if not self._sheets_service:
            raise ValueError("Not connected to Google Workspace. Please connect first.")

        try:
            current_date = datetime.now()
            days_since_monday = current_date.weekday()
            week_start = current_date.date() - timedelta(days=days_since_monday)
            current_week_sheet = f"Week_{week_start.strftime('%Y_%m_%d')}"

            logger.info(f"Checking {task_type} tasks in sheet: {current_week_sheet}")

            tasks_to_check = []

            try:
                data = (
                    self._sheets_service.spreadsheets()
                    .values()
                    .get(
                        spreadsheetId=spreadsheet_id, range=f"'{current_week_sheet}'!A:I"
                    )
                    .execute()
                )

                if not data.get("values"):
                    logger.info(f"No data found in sheet {current_week_sheet}")
                    return tasks_to_check

                for row in data.get("values", [])[1:]:
                    if len(row) >= 8:
                        item_id = row[0] if len(row) > 0 else ""
                        task = row[2] if len(row) > 2 else ""
                        status = row[5] if len(row) > 5 else ""
                        due_date_str = row[7] if len(row) > 7 else ""
                        review_date_str = row[8] if len(row) > 8 else ""
                        member_emails = row[4] if len(row) > 4 else ""

                        if status in ["In Progress", "Blocked"]:
                            date_to_check = None
                            date_str = ""

                            if task_type == "overdue" and due_date_str:
                                date_to_check = due_date_str
                                date_str = due_date_str
                            elif task_type == "review" and review_date_str:
                                date_to_check = review_date_str
                                date_str = review_date_str

                            if date_to_check:
                                try:
                                    check_date = parser.parse(date_to_check)
                                    if check_date.date() < current_date.date():
                                        tasks_to_check.append(
                                            {
                                                "ItemID": item_id,
                                                "Task": task,
                                                "Date": date_str,
                                                "Status": status,
                                                "Worksheet": current_week_sheet,
                                                "MemberEmails": member_emails,
                                                "TaskType": task_type,
                                            }
                                        )
                                except Exception as e:
                                    logger.warning(
                                        f"Error parsing {task_type} date '{date_to_check}' for task '{task}': {str(e)}"
                                    )
                                    continue

            except Exception as e:
                logger.warning(
                    f"Error processing worksheet {current_week_sheet}: {str(e)}"
                )
                return tasks_to_check

            if channel_name and tasks_to_check:
                message = f"{task_type.title()} Tasks in {current_week_sheet}:\n"
                for task in tasks_to_check:
                    date_label = "Due" if task_type == "overdue" else "Review"
                    message += f"{task['ItemID']}: {task['Task']} ({date_label}: {task['Date']})\n"

                self.send_message_to_channel(channel_name, message)

            if tasks_to_check and meeting:
                try:
                    meeting_summary = f"{task_type.title()} Tasks Review Meeting"

                    meeting_result = self.schedule_meeting(
                        summary=meeting_summary,
                        tasks=tasks_to_check,
                        duration_minutes=meeting_duration,
                        date=meeting_date,
                        time_zone=time_zone,
                    )

                    if channel_name:
                        meeting_message = f"Meeting Scheduled\n{meeting_result}"
                        self.send_message_to_channel(channel_name, meeting_message)

                    logger.info(
                        f"Meeting scheduled for {len(tasks_to_check)} tasks needing attention"
                    )

                except Exception as e:
                    logger.error(
                        f"Error scheduling meeting for tasks needing attention: {str(e)}"
                    )
                    if channel_name:
                        error_message = f"Failed to schedule meeting for {task_type} tasks: {str(e)}"
                        self.send_message_to_channel(channel_name, error_message)

            return tasks_to_check

        except Exception as e:
            logger.error("Error checking overdue tasks: %s", str(e))
            raise

    @procedure("to find meeting slots", connection_required=True)
    def find_available_meeting_slots(
        self,
        attendee_list: List[str],
        duration_minutes: int = 60,
        date: str = None,
        time_zone: str = "US/Eastern",
    ) -> List[Dict[str, Any]]:
        """
        Finds available meeting slots for a group of attendees.

        Args:
            attendee_list: List of attendee email addresses.
            duration_minutes: Duration of the meeting in minutes.
            date: Date for search (format: "YYYY-MM-DD").
            time_zone: Time zone for the search (default: "US/Eastern").

        Returns:
            List of available time slots.

        Example:
            >>> find meeting slots with
            ...     the attendee list is ["user1@company.com", "user2@company.com"]
            ...     the duration is 30 minutes
            ...     the date is "2025-08-01"
            ...     the time zone is "US/Eastern"
        """
        if not self._calendar_service:
            raise ValueError("Not connected to Google Calendar. Please connect first.")

        try:
            if not date:
                date = datetime.now().strftime("%Y-%m-%d")

            tz = pytz.timezone(time_zone)
            start_of_day = tz.localize(datetime.strptime(date, "%Y-%m-%d"))
            
            if start_of_day.weekday() >= 5:
                days_to_add = 7 - start_of_day.weekday()
                start_of_day = start_of_day + timedelta(days=days_to_add)
                logger.info(f"Requested date was a weekend. Rescheduled to {start_of_day.strftime('%Y-%m-%d')}")
            
            end_of_day = start_of_day + timedelta(days=1) - timedelta(seconds=1)

            time_min = start_of_day.isoformat()
            time_max = end_of_day.isoformat()

            body = {
                "timeMin": time_min,
                "timeMax": time_max,
                "timeZone": time_zone,
                "items": [{"id": attendee} for attendee in attendee_list],
            }

            freebusy_result = (
                self._calendar_service.freebusy().query(body=body).execute()
            )
            calendars = freebusy_result.get("calendars", {})

            all_busy_periods = []
            accessible_calendars = []
            inaccessible_calendars = []

            for attendee, calendar_info in calendars.items():
                if "busy" in calendar_info:
                    all_busy_periods.extend(calendar_info["busy"])
                    accessible_calendars.append(attendee)
                elif "errors" in calendar_info:
                    inaccessible_calendars.append(attendee)
                    print(
                        f"Cannot access calendar for {attendee}: {calendar_info['errors']}"
                    )

            if not accessible_calendars:
                print("No accessible calendars found. Cannot find available slots.")
                return []

            all_busy_periods.sort(key=lambda x: x["start"])

            available_slots = []
            current_time = start_of_day
            end_time = end_of_day

            while current_time < end_time:
                slot_start = current_time
                slot_end = slot_start + timedelta(minutes=duration_minutes)

                if slot_start.weekday() >= 5:
                    current_time += timedelta(minutes=duration_minutes)
                    continue

                if slot_start.hour < 9 or slot_start.hour >= 17:
                    current_time += timedelta(minutes=duration_minutes)
                    continue

                slot_available = True
                for busy_period in all_busy_periods:
                    busy_start = datetime.strptime(
                        busy_period["start"], "%Y-%m-%dT%H:%M:%S%z"
                    )
                    busy_end = datetime.strptime(
                        busy_period["end"], "%Y-%m-%dT%H:%M:%S%z"
                    )

                    slot_start_utc = slot_start.astimezone(pytz.UTC)
                    slot_end_utc = slot_end.astimezone(pytz.UTC)

                    if slot_start_utc < busy_end and slot_end_utc > busy_start:
                        slot_available = False
                        break

                if slot_available:
                    available_slots.append(
                        {
                            "start_time": slot_start.strftime("%Y-%m-%d %H:%M:%S"),
                            "end_time": slot_end.strftime("%Y-%m-%d %H:%M:%S"),
                            "duration_minutes": duration_minutes,
                            "attendees": attendee_list,
                            "timezone": time_zone,
                        }
                    )

                current_time += timedelta(minutes=duration_minutes)

            return available_slots

        except Exception as e:
            logger.error("Error finding available meeting slots: %s", str(e))
            raise

    @procedure("to schedule a meeting", connection_required=True)
    def schedule_meeting(
        self,
        summary: str,
        tasks: List[Dict[str, Any]],
        duration_minutes: int = 60,
        date: str = None,
        time_zone: str = "US/Eastern",
    ) -> str:
        """
        Schedules a meeting using Google Calendar by finding the earliest available slot for task participants.

        Args:
            summary: Meeting title.
            tasks: List of task dictionaries containing member emails and task information.
            duration_minutes: Duration of the meeting in minutes (default: 60).
            date: Date for the meeting (format: "YYYY-MM-DD"). If not provided, uses today.
            time_zone: Time zone for the meeting (default: "US/Eastern").

        Returns:
            Meeting event ID and scheduling details.

        Example:
            >>> schedule a meeting with
            ...     the summary is "Task Review Meeting"
            ...     the tasks are [{"MemberEmails": "user1@company.com, user2@company.com", "Task": "Project Review"}]
            ...     the duration is 60 minutes
            ...     the date is "2025-08-01"
            ...     the time zone is "US/Eastern"
        """
        try:
            attendee_emails = set()
            task_details = []

            for task in tasks:
                if task.get("MemberEmails"):
                    emails = [
                        email.strip()
                        for email in task["MemberEmails"].split(",")
                        if email.strip()
                    ]
                    attendee_emails.update(emails)

                    task_details.append(
                        f"{task.get('ItemID', '')}: {task.get('Task', '')}"
                    )

            if not attendee_emails:
                return "No valid email addresses found in the provided tasks."

            attendee_list = list(attendee_emails)

            available_slots = self.find_available_meeting_slots(
                attendee_list=attendee_list,
                duration_minutes=duration_minutes,
                date=date,
                time_zone=time_zone,
            )

            if not available_slots:
                return f"No available meeting slots found for {attendee_list} on {date or 'today'}. Please try a different date or time."

            earliest_slot = available_slots[0]
            start_time = earliest_slot["start_time"]
            end_time = earliest_slot["end_time"]

            start_datetime = datetime.strptime(start_time, "%Y-%m-%d %H:%M:%S")
            end_datetime = datetime.strptime(end_time, "%Y-%m-%d %H:%M:%S")

            description = f"Meeting to discuss the following tasks:\n" + "\n".join(
                task_details
            )

            event = {
                "summary": summary,
                "description": description,
                "start": {
                    "dateTime": start_datetime.isoformat(),
                    "timeZone": time_zone,
                },
                "end": {
                    "dateTime": end_datetime.isoformat(),
                    "timeZone": time_zone,
                },
                "attendees": [{"email": email} for email in attendee_list],
                "conferenceData": {
                    "createRequest": {
                        "requestId": f"meet-{int(time.time())}",
                        "conferenceSolutionKey": {"type": "hangoutsMeet"},
                    }
                },
                "reminders": {
                    "useDefault": False,
                    "overrides": [
                        {"method": "email", "minutes": 24 * 60},
                        {"method": "popup", "minutes": 10},
                    ],
                },
            }

            scheduled_event = (
                self._calendar_service.events()
                .insert(
                    calendarId="primary",
                    body=event,
                    conferenceDataVersion=1,
                    sendUpdates="all",
                )
                .execute()
            )

            meeting_link = ""
            if (
                "conferenceData" in scheduled_event
                and "entryPoints" in scheduled_event["conferenceData"]
            ):
                for entry_point in scheduled_event["conferenceData"]["entryPoints"]:
                    if entry_point.get("entryPointType") == "video":
                        meeting_link = entry_point.get("uri", "")
                        break

            meeting_info = f"Meeting '{summary}' scheduled successfully for {start_time} to {end_time} with {len(attendee_list)} participants.\nEvent ID: {scheduled_event['id']}"

            if meeting_link:
                meeting_info += f"\nMeeting Link: {meeting_link}"
            else:
                meeting_info += (
                    "\nNote: Meeting link could not be generated automatically."
                )

            return meeting_info

        except Exception as e:
            logger.error("Error scheduling meeting: %s", str(e))
            raise
