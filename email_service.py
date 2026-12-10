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
    """Generate a 6-digit verification code"""
    return ''.join([str(secrets.randbelow(10)) for _ in range(6)])

def send_verification_email(to_email: str, code: str) -> bool:
    """Send a verification email with the code using modern Brevo SDK"""
    try:
        # 1. Initialize the client with your API key
        api_key = os.getenv("BREVO_API_KEY")
        client = Brevo(api_key=api_key)
        
        # 2. Send the email
        client.transactional_emails.send_transac_email(
            html_content=f"""
                <h2>Welcome to Echo Cloud!</h2>
                <p>Your verification code is:</p>
                <h1 style="color: #4F46E5; font-size: 32px; letter-spacing: 5px;">{code}</h1>
                <p>This code expires in 10 minutes.</p>
                <p>If you didn't request this, please ignore this email.</p>
            """,
            sender=SendTransacEmailRequestSender(
                # ⚠️ CRITICAL: Replace this with the email you verified in Brevo!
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