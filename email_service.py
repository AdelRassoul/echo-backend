import os
import secrets
from dotenv import load_dotenv
from brevo import Brevo
from brevo.transactional_emails import (
    SendTransacEmailRequestSender,
    SendTransacEmailRequestToItem,
)

load_dotenv()

def generate_verification_code() -> str:
    return ''.join([str(secrets.randbelow(10)) for _ in range(6)])

def send_verification_email(to_email: str, code: str) -> bool:
    try:
        # 1. Get API key from environment
        api_key = os.getenv("BREVO_API_KEY")
        if not api_key:
            print("❌ ERROR: BREVO_API_KEY not found in environment variables!")
            return False

        # 2. Initialize the client
        client = Brevo(api_key=api_key)
        
        # 3. Send the transactional email
        client.transactional_emails.send_transac_email(
            html_content=f"""
                <h2>Welcome to Echo Cloud!</h2>
                <p>Your verification code is:</p>
                <h1 style="color: #4F46E5; font-size: 32px; letter-spacing: 5px;">{code}</h1>
                <p>This code expires in 10 minutes.</p>
            """,
            sender=SendTransacEmailRequestSender(
                # ⚠️ CRITICAL: This MUST be the exact email you verified in Brevo's "Senders & IP"
                email="your_verified_email@example.com", 
                name="Echo Cloud"
            ),
            subject="Verify your Echo Cloud account",
            to=[SendTransacEmailRequestToItem(email=to_email)],
        )
        print(f"✅ Email successfully sent to {to_email}")
        return True
        
    except Exception as e:
        print(f"❌ Brevo Email Error: {e}")
        return False