"""Synthetic Gmail/Calendar fixtures used by the demo workspace and benchmark.

The inbox contains 50 realistic messages across five simulated days. Each
message has a hand-assigned ground-truth label. These are synthetic messages,
not real user mail, so accuracy measured here is a regression metric and not a
claim about performance on a live personal inbox.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .scheduling import get_tz

_DAILY_TIMES: tuple[time, ...] = (
    time(8, 35),
    time(9, 20),
    time(10, 10),
    time(11, 0),
    time(11, 45),
    time(12, 30),
    time(13, 40),
    time(14, 55),
    time(16, 10),
    time(17, 20),
)


def _t(
    day: int,
    idx: int,
    sender_name: str,
    sender_email: str,
    subject: str,
    body: str,
    *,
    label: str,
    needs_reply: bool,
    routine: bool = False,
    priority: str = "normal",
) -> dict[str, Any]:
    return {
        "key": f"demo-d{day}-{idx + 1:02d}",
        "day": day,
        "index": idx,
        "sender_name": sender_name,
        "sender_email": sender_email,
        "subject": subject,
        "body": body.strip(),
        "label": label,
        "needs_reply": needs_reply,
        "routine": routine,
        "priority": priority,
    }


TEMPLATES: tuple[dict[str, Any], ...] = (
    # ------------------------------------------------------------------ Day 1
    _t(
        1, 0, "Priya Sharma", "priya.sharma@cambridge-inst.edu",
        "Reminder: internship offer acceptance closes Friday",
        """Hi Soujanya,

This is a gentle reminder that your internship offer acceptance form is due Friday, 19 December. Please sign and submit the acceptance form on the placement portal before 5:00 PM. Let me know if you have any questions.

Best,
Priya Sharma
Placement Coordinator""",
        label="Action Needed", needs_reply=True, priority="high",
    ),
    _t(
        1, 1, "Arjun Mehta", "arjun.mehta@example.com",
        "Quick 30-min sync on InboxPilot?",
        """Hi Soujanya,

I'd love to hear how InboxPilot is coming along. Could we do a quick 30-minute call on Thursday at 3:00 PM? I'm flexible if another time suits you better.

Thanks,
Arjun""",
        label="Meeting", needs_reply=True, routine=True,
    ),
    _t(
        1, 2, "CloudLabs Billing", "billing@cloudlabs.example",
        "Invoice INV-2042 is due on Friday",
        """Hi Soujanya,

Your CloudLabs workspace invoice INV-2042 for ₹1,499 is due on Friday, 19 December. Please pay using the payment link in your billing dashboard. Late payments may incur a penalty.

Regards,
CloudLabs Billing""",
        label="Finance", needs_reply=True, priority="high",
    ),
    _t(
        1, 3, "The Pragmatic Engineer", "newsletter@pragmaticengineer.com",
        "What changed in AI tooling this week",
        """This week: new agent frameworks, a faster inference stack, and lessons from shipping MCP servers in production.

Read online · Unsubscribe · Manage preferences

You're receiving this newsletter because you signed up at pragmaticengineer.com.""",
        label="Newsletter", needs_reply=False, priority="low",
    ),
    _t(
        1, 4, "Google", "no-reply@accounts.google.com",
        "Security alert: new sign-in on Windows",
        """A new sign-in to your Google Account was detected on Windows in Bengaluru.

If this was you, no action is needed. If not, secure your account now.

Do not reply to this email. This is an automated security notification.""",
        label="FYI", needs_reply=False, priority="high",
    ),
    _t(
        1, 5, "Akhil", "akhil.k@gmail.com",
        "Dinner this Saturday?",
        """Hey Soujanya!

It's been ages since we caught up. A few of us are planning dinner this Saturday around 8 PM at the new place on Church Street. Are you in?

Akhil""",
        label="Personal", needs_reply=True,
    ),
    _t(
        1, 6, "Google Calendar", "calendar-notification@google.com",
        "Invitation: Sprint planning @ Tue 20 Dec, 10:00 – 11:00 (IST)",
        """You have been invited to the following event.

Sprint planning
Tuesday 20 December 2026, 10:00 – 11:00 IST
Google Meet joining info will be included in the event.

Going? Yes - Maybe - No""",
        label="Meeting", needs_reply=False,
    ),
    _t(
        1, 7, "Amazon.in", "shipment-tracking@amazon.in",
        "Your order has shipped",
        """Your order #402-1187362 has shipped and is expected to arrive tomorrow.

Track your package in Your Orders. This message was sent from a notification-only address that cannot accept incoming email.""",
        label="FYI", needs_reply=False, priority="low",
    ),
    _t(
        1, 8, "Ananya Rao", "ananya.rao@cambridge-inst.edu",
        "Please confirm you received the updated workshop schedule",
        """Hi Soujanya,

I've shared the updated workshop schedule for next week. Could you please confirm you received it so I can close the loop with the venue team?

Thanks,
Ananya""",
        label="Action Needed", needs_reply=True, routine=True,
    ),
    _t(
        1, 9, "Amma", "sunitha.dodawad@gmail.com",
        "Call me when you're free this weekend",
        """Hi kanna,

I tried calling you today. Nothing urgent — just wanted to hear how your project is going. Call me when you get some time this weekend.

Love,
Amma""",
        label="Personal", needs_reply=True,
    ),
    # ------------------------------------------------------------------ Day 2
    _t(
        2, 0, "Rohan Kulkarni", "rohan@brightbridge.example",
        "Contract renewal needs your signature by Thursday",
        """Hi Soujanya,

Please review the attached client services agreement and sign the renewal by Thursday so we can continue the engagement without a gap. Let me know if legal wants any changes.

Rohan""",
        label="Action Needed", needs_reply=True, priority="high",
    ),
    _t(
        2, 1, "Neha Verma", "neha.verma@example.com",
        "Can we move our mentor check-in to tomorrow at 3:00 PM?",
        """Hi Soujanya,

Something came up on my side, so I need to move our mentor check-in. Would tomorrow at 3:00 PM work for you instead? Sorry for the short notice!

Neha""",
        label="Meeting", needs_reply=True, routine=True,
    ),
    _t(
        2, 2, "Canva", "billing@canva.com",
        "Your receipt from Canva",
        """Thanks for your payment. This email confirms your payment of ₹499.00 for Canva Pro (monthly) on 16 December.

Invoice number INV-CANVA-88213 is attached. This is an automated receipt; no reply is needed.""",
        label="Finance", needs_reply=False,
    ),
    _t(
        2, 3, "Figma Community", "newsletter@figma.com",
        "Figma Community newsletter: 6 plugins for faster prototypes",
        """Fresh this week: six community plugins for faster prototyping, a new auto-layout trick, and a community file worth remixing.

Read more in your browser. You're receiving this because you subscribed. Unsubscribe.""",
        label="Newsletter", needs_reply=False, priority="low",
    ),
    _t(
        2, 4, "CloudSecure", "no-reply@cloudsecure.example",
        "Your verification code is 482913",
        """Use verification code 482913 to finish signing in. It expires in 10 minutes.

Never share this code with anyone. This is an automated message, please do not reply.""",
        label="FYI", needs_reply=False,
    ),
    _t(
        2, 5, "Prof. Rao", "rao@cambridge-inst.edu",
        "Please review and sign your internship endorsement form by tomorrow",
        """Dear Soujanya,

Your internship endorsement form is ready for review. Please read the attached undertaking carefully and sign it by tomorrow at 5 PM so the department can forward it. If you disagree with any clause, email me separately.

Prof. Rao""",
        label="Action Needed", needs_reply=True, priority="high",
    ),
    _t(
        2, 6, "Sriya", "sriya.k@gmail.com",
        "Congratulations on the InboxPilot demo!",
        """Hey Soujanya!

Just saw the demo video you posted — congratulations! The dashboard looks so clean and I know how much work went into it. So happy for you!

Sriya""",
        label="Personal", needs_reply=False,
    ),
    _t(
        2, 7, "IRCTC", "no-reply@irctc.example",
        "Booking confirmed: PNR 284-901-3372",
        """Your train ticket has been booked successfully.

PNR: 284-901-3372 · Coach S4 · Seat 32 · Bengaluru to Hubballi

Happy journey! This is a system-generated email, please do not reply.""",
        label="FYI", needs_reply=False, priority="low",
    ),
    _t(
        2, 8, "Meghana", "meghana@example.com",
        "Are you free for a 20-minute portfolio review next week?",
        """Hi Soujanya,

I'd really value your feedback on my design portfolio before I apply for internships. Could we do a 20-minute call sometime next week? Any afternoon works for me — let me know what fits your calendar.

Thanks!
Meghana""",
        label="Meeting", needs_reply=True, routine=True,
    ),
    _t(
        2, 9, "Product Hunt Daily", "newsletter@producthunt.com",
        "Top 5 launches today: agents, notebooks and more",
        """Here are today's top launches, hand-picked by the Product Hunt team:

1. A tiny email agent
2. A notebook for AI research
3. An open-source MCP client

Read more · Unsubscribe from Product Hunt Daily.""",
        label="Newsletter", needs_reply=False, priority="low",
    ),
    # ------------------------------------------------------------------ Day 3
    _t(
        3, 0, "Dr. Iyer", "iyer@cambridge-inst.edu",
        "Cloud Security lab submission is still pending",
        """Hello Soujanya,

The Cloud Security lab report is still showing as not submitted on the portal. Please complete and upload it before the deadline tonight at 11:59 PM to avoid a grade penalty. This is your final reminder.

Dr. Iyer""",
        label="Action Needed", needs_reply=True, priority="high",
    ),
    _t(
        3, 1, "Karthik", "karthik@example.com",
        "Confirming our project demo slot",
        """Hi Soujanya,

Just confirming our InboxPilot project demo for tomorrow at 4:00 PM. Does that still work for you? I'll send the Google Meet link once you confirm.

Karthik""",
        label="Meeting", needs_reply=True, routine=True,
    ),
    _t(
        3, 2, "HDFC Bank", "alerts@hdfcbank.example",
        "Reimbursement approved — update your bank details",
        """Dear Customer,

Your reimbursement claim of ₹3,200 has been approved. To release the payment, update your bank account number and IFSC on the secure portal within 24 hours.

Do not share your password or OTP with anyone.""",
        label="Finance", needs_reply=True, priority="high",
    ),
    _t(
        3, 3, "TLDR AI", "dan@tldrnewsletter.com",
        "Gemini updates, tiny agents, and a new open model",
        """Good morning! Here's what matters in AI today:

• A new Gemini release for developers
• Tiny agents that run on a laptop
• An open-weights model tuned for tool use

Read the full edition online · Unsubscribe · Sponsor TLDR""",
        label="Newsletter", needs_reply=False, priority="low",
    ),
    _t(
        3, 4, "GitHub", "notifications@github.com",
        "Deployment to production failed for soujanya-77/email-agent",
        """Workflow run #128 failed on main.

View the run log on GitHub to see which step failed. You are receiving this because you are watching this repository.""",
        label="FYI", needs_reply=False, priority="high",
    ),
    _t(
        3, 5, "Rohan", "rohan.photos@gmail.com",
        "Photos from the hackathon",
        """Hey!

Finally sorted through the hackathon photos — here's the album link. Some great shots from our demo table.

No need to reply, just enjoy!

Rohan""",
        label="Personal", needs_reply=False, priority="low",
    ),
    _t(
        3, 6, "Kavya", "kavya@cambridge-inst.edu",
        "Could you acknowledge receipt of the lab schedule?",
        """Hi Soujanya,

I've uploaded the revised lab schedule for the IoT course. Please acknowledge that you have received it so I can mark the distribution complete.

Thanks,
Kavya""",
        label="Action Needed", needs_reply=True, routine=True,
    ),
    _t(
        3, 7, "Swiggy", "no-reply@swiggy.in",
        "Your order has been delivered",
        """Your order from Truffles has been delivered. Enjoy your meal!

Rate your experience in the app. This is an automated notification — please do not reply.""",
        label="FYI", needs_reply=False, priority="low",
    ),
    _t(
        3, 8, "Google Calendar", "calendar-notification@google.com",
        "Updated invitation: Cloud Security lab review @ Thu 18 Dec, 11:00 – 11:45 (IST)",
        """This event has been updated.

Cloud Security lab review
Thursday 18 December 2026, 11:00 – 11:45 IST
Google Meet joining info is in the calendar event.

Going? Yes - Maybe - No""",
        label="Meeting", needs_reply=False,
    ),
    _t(
        3, 9, "Dad", "dad.dodawad@gmail.com",
        "Your train tickets are booked — send me your PNR?",
        """Hi Soujanya,

I booked your train tickets home for the break. You should get the confirmation soon. Can you check and send me the PNR and coach details when you get a chance?

See you soon!
Dad""",
        label="Personal", needs_reply=True,
    ),
    # ------------------------------------------------------------------ Day 4
    _t(
        4, 0, "Deepa", "deepa@fintechco.example",
        "Can you review the attached proposal and share feedback by EOD?",
        """Hi Soujanya,

Attached is the draft project proposal I mentioned. Could you read it and share your feedback by EOD today? Specifically, I'd like your view on the timeline and scope before we send it to the client tomorrow.

Thanks,
Deepa""",
        label="Action Needed", needs_reply=True, priority="high",
    ),
    _t(
        4, 1, "Sneha", "sneha@example.com",
        "Can we move our 1:1 to tomorrow at 3:00 PM?",
        """Hi Soujanya,

Something came up at 10:00 AM tomorrow, so could we push our 1:1 to 3:00 PM instead? Let me know if that works.

Thanks,
Sneha""",
        label="Meeting", needs_reply=True, routine=True,
    ),
    _t(
        4, 2, "Google Workspace", "billing@google.com",
        "Receipt for your Google Workspace payment",
        """Thanks for your payment.

This email confirms your payment of ₹1,180.00 for Google Workspace Business Starter on 18 December. Invoice number 5182-7741-9021 is available in your Admin console.

This is an automated receipt; no action is needed.""",
        label="Finance", needs_reply=False, priority="low",
    ),
    _t(
        4, 3, "The Batch", "newsletter@deeplearning.ai",
        "The Batch — issue #312: Agents that ship",
        """This issue: what it takes to put AI agents in production, a survey of evaluation tools, and a short course on tool-using models.

Read in browser · Unsubscribe · The Batch is a weekly newsletter from DeepLearning.AI.""",
        label="Newsletter", needs_reply=False, priority="low",
    ),
    _t(
        4, 4, "Careers at Zoho", "careers@zoho.example",
        "We received your application for AI Automation Intern",
        """Thank you for applying to the AI Automation Intern role.

Your application has been received and is under review. We'll contact you if your profile matches. This is an automated message — please do not reply.""",
        label="FYI", needs_reply=False,
    ),
    _t(
        4, 5, "Ishita", "ishita.k@gmail.com",
        "Happy Diwali! 🪔",
        """Hey Soujanya!

Wishing you and your family a very happy Diwali. Hope the celebrations at home are wonderful this year. Let's catch up after the festival — are you free for a call this weekend?

Ishita""",
        label="Personal", needs_reply=True,
    ),
    _t(
        4, 6, "Nikhil — Lab Office", "laboffice@cambridge-inst.edu",
        "Quick confirmation needed: did you receive the IoT lab kit?",
        """Hi Soujanya,

We handed out the IoT lab kits yesterday. Please confirm you received yours with all components so we can update the inventory sheet.

Thanks,
Nikhil
Lab Office""",
        label="Action Needed", needs_reply=True, routine=True,
    ),
    _t(
        4, 7, "Aditya Rao", "aditya.rao@example.com",
        "Can we move our 1:1 to tomorrow at 3:00 PM?",
        """Hi Soujanya,

I have a lab viva that clashes with our usual slot. Could we push our 1:1 to tomorrow at 3:00 PM instead? Let me know if that works for you.

Thanks,
Aditya""",
        label="Meeting", needs_reply=True, routine=True,
    ),
    _t(
        4, 8, "Google", "no-reply@google.com",
        "Low storage alert: 92% of your Google Drive is full",
        """Your Google Drive storage is almost full. Once you reach 100%, you won't be able to upload new files or receive emails in Gmail.

Free up space or get more storage. This is an automated alert; no reply is needed.""",
        label="FYI", needs_reply=False,
    ),
    _t(
        4, 9, "HDFC Bank Cards", "statements@hdfcbank.example",
        "Your monthly card statement is ready",
        """Your credit card statement for November 2026 is now available.

Total amount due: ₹6,482. Payment due date: 28 December. View your statement in the app.

Please do not reply to this automated email.""",
        label="Finance", needs_reply=True, priority="high",
    ),
    # ------------------------------------------------------------------ Day 5
    _t(
        5, 0, "Dr. Mehta", "mehta@cambridge-inst.edu",
        "Project abstract submission closes today at 6 PM",
        """Dear Soujanya,

This is a reminder that the final project abstract for your IoT course is due today at 6:00 PM. Please submit it on the department portal. Abstracts received after the deadline will not be considered for the showcase.

Regards,
Dr. Mehta""",
        label="Action Needed", needs_reply=True, priority="high",
    ),
    _t(
        5, 1, "Exam Cell", "examcell@cambridge-inst.edu",
        "Please confirm receipt of your NPTEL exam hall ticket",
        """Dear Soujanya,

Your NPTEL exam hall ticket has been emailed to you. Kindly confirm receipt so we can update the exam records. If you notice any incorrect details, contact the exam cell separately.

Exam Cell""",
        label="Action Needed", needs_reply=True, routine=True,
    ),
    _t(
        5, 2, "Vikram", "vikram@example.com",
        "Quick call today at 3:00 PM about the dashboard?",
        """Hi Soujanya,

Do you have 30 minutes today at 3:00 PM for a quick call about the dashboard layout? I have a couple of questions about the approval flow and would love your input.

Thanks,
Vikram""",
        label="Meeting", needs_reply=True, routine=True,
    ),
    _t(
        5, 3, "Google Calendar", "calendar-notification@google.com",
        "Invitation: Team sync @ Fri 19 Dec, 10:00 – 10:30 (IST)",
        """You have been invited to the following event.

Team sync
Friday 19 December 2026, 10:00 – 10:30 IST
Google Meet joining info will be included in the event.

Going? Yes - Maybe - No""",
        label="Meeting", needs_reply=False,
    ),
    _t(
        5, 4, "Sneha", "sneha.friend@gmail.com",
        "Wedding invitation for next month!",
        """Hey Soujanya!

Big news — I'm getting married next month, and I'd love for you to be there! I'm sending the invitation card soon. Let me know if you can make it so I can save you a seat.

Sneha""",
        label="Personal", needs_reply=True,
    ),
    _t(
        5, 5, "Airtel", "billing@airtel.example",
        "Payment received: your monthly internet bill",
        """Thank you for your payment of ₹799 for your Airtel Xstream Fiber bill.

This receipt confirms that your account is up to date. No action is required. This is an automated email, please do not reply.""",
        label="Finance", needs_reply=False, priority="low",
    ),
    _t(
        5, 6, "JavaScript Weekly", "newsletter@javascriptweekly.com",
        "JavaScript Weekly #761: Tiny agents and faster builds",
        """This week in JS: a tiny agent library, faster builds with a new bundler, and five utilities worth bookmarking.

Read the full issue in your browser · Unsubscribe · JavaScript Weekly is a free weekly newsletter.""",
        label="Newsletter", needs_reply=False, priority="low",
    ),
    _t(
        5, 7, "Delhivery", "notifications@delhivery.example",
        "Your package is out for delivery",
        """Your package is out for delivery today and should arrive between 2 PM and 6 PM.

Tracking ID: DL-4829-1173. This is an automated notification; please do not reply.""",
        label="FYI", needs_reply=False, priority="low",
    ),
    _t(
        5, 8, "Riya", "riya@gmail.com",
        "Weekend trek photos are up!",
        """Hey Soujanya!

The trek photos are finally sorted. Here's the shared album link — the sunrise ones turned out so well!

No need to reply, just take a look when you're free.

Riya""",
        label="Personal", needs_reply=False, priority="low",
    ),
    _t(
        5, 9, "Nikhil", "nikhil@gmail.com",
        "Board game night on Sunday?",
        """Hey Soujanya!

We're doing a board game night at my place this Sunday around 6 PM. There will be pizza and way too many dice. Are you coming?

Nikhil""",
        label="Personal", needs_reply=True,
    ),
)

TEMPLATE_BY_KEY: dict[str, dict[str, Any]] = {t["key"]: t for t in TEMPLATES}
assert len(TEMPLATES) == 50, "demo inbox must contain exactly 50 messages"
assert len(TEMPLATE_BY_KEY) == 50


def build_demo_emails(
    now: datetime,
    tz_name: str = "Asia/Kolkata",
    *,
    recipient: str = "soujanya@example.com",
    only_days: set[int] | None = None,
) -> list[dict[str, Any]]:
    """Return public inbox dicts for all five demo days ending on `now`'s day."""
    tz = get_tz(tz_name)
    local_now = now.astimezone(tz)
    today = local_now.date()
    emails: list[dict[str, Any]] = []
    for tpl in TEMPLATES:
        day = int(tpl["day"])
        if only_days is not None and day not in only_days:
            continue
        index = int(tpl["index"])
        day_date = today - timedelta(days=5 - day)
        if day_date == today:
            # The current day's mail is compressed into the hours before "now"
            # so the demo never contains messages from the future.
            received = local_now - timedelta(minutes=(10 - index) * 14 + 8)
        else:
            received = datetime.combine(day_date, _DAILY_TIMES[index], tzinfo=tz)
        emails.append(
            {
                "id": tpl["key"],
                "thread_id": f"demo-thread-{day}-{index + 1:02d}",
                "sender_name": tpl["sender_name"],
                "sender_email": tpl["sender_email"],
                "recipient": recipient,
                "subject": tpl["subject"],
                "body": tpl["body"],
                "snippet": " ".join(tpl["body"].split())[:150],
                "received_at": received.isoformat(),
                "source": "demo",
            }
        )
    emails.sort(key=lambda e: e["received_at"], reverse=True)
    return emails


def build_demo_events(now: datetime, tz_name: str = "Asia/Kolkata") -> list[dict[str, Any]]:
    """Calendar events around `now` used by the demo Calendar MCP server."""
    tz = get_tz(tz_name)
    local_now = now.astimezone(tz)
    today = local_now.date()

    def event(day_offset: int, start_hm: tuple[int, int], end_hm: tuple[int, int], title: str, location: str = "") -> dict[str, Any]:
        day = today + timedelta(days=day_offset)
        start = datetime.combine(day, time(*start_hm), tzinfo=tz)
        end = datetime.combine(day, time(*end_hm), tzinfo=tz)
        return {
            "id": f"demo-event-{day_offset}-{start_hm[0]}{start_hm[1]}",
            "title": title,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "location": location,
            "calendar": "primary",
            "all_day": False,
        }

    return [
        event(0, (9, 30), (10, 0), "Daily standup", "Google Meet"),
        event(0, (11, 0), (12, 0), "InboxPilot project sync", "Lab 3"),
        event(0, (14, 0), (14, 45), "Mentor check-in", "Google Meet"),
        event(1, (10, 0), (10, 45), "Cloud lab review", "Block C, Room 12"),
        event(1, (15, 0), (16, 0), "Client demo dry run", "Google Meet"),
        event(2, (11, 30), (12, 15), "1:1 with mentor", "Google Meet"),
        event(3, (9, 30), (10, 30), "Sprint planning", "Google Meet"),
        event(4, (14, 0), (15, 0), "Team retro", "Google Meet"),
    ]


def ground_truth_by_email_id() -> dict[str, dict[str, Any]]:
    return {
        tpl["key"]: {
            "label": tpl["label"],
            "routine": tpl["routine"],
            "needs_reply": tpl["needs_reply"],
            "priority": tpl["priority"],
            "day": tpl["day"],
        }
        for tpl in TEMPLATES
    }
