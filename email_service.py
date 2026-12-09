import resend
import os
import secrets
from dotenv import load_dotenv

load_dotenv()

resend.api_key = os.getenv("RESEND_API_KEY")

def generate_verification_code() -> str:
    """Generate a 6-digit verification code"""
    return ''.join([str(secrets.randbelow(10)) for _ in range(6)])

def send_verification_email(to_email: str, code: str) -> bool:
    """Send a verification email with the code"""
    try:
        params = {
            "from": "Echo Cloud <onboarding@resend.dev>",  # Resend's test domain
            "to": [to_email],
            "subject": "Verify your Echo Cloud account",
            "html": f"""
                <h2>Welcome to Echo Cloud!</h2>
                <p>Your verification code is:</p>
                <h1 style="color: #4F46E5; font-size: 32px; letter-spacing: 5px;">{code}</h1>
                <p>This code expires in 10 minutes.</p>
                <p>If you didn't request this, please ignore this email.</p>
            """
        }
        
        resend.Emails.send(params)
        return True
    except Exception as e:
        print(f"Email error: {e}")
        return False