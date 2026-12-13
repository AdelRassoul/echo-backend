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
    print(f"🔥 DEBUG: Attempting to send email to {to_email}")
    
    # 1. Check if API key exists
    api_key = os.getenv("BREVO_API_KEY")
    if not api_key:
        print("❌ CRITICAL ERROR: BREVO_API_KEY is missing from environment variables!")
        return False
    
    # Mask the key for safety, but show first 10 chars to prove it loaded
    masked_key = api_key[:10] + "..." + api_key[-4:] if len(api_key) > 14 else "INVALID_LENGTH"
    print(f"🔥 DEBUG: API Key loaded (starts with): {masked_key}")

    try:
        client = Brevo(api_key=api_key)
        
        # ⚠️ CRITICAL: This MUST be the exact email you verified in Brevo's "Senders & IP"
        sender_email = "ad.rassoul110@gmail.com" # <--- YOU MUST CHANGE THIS LINE
        
        print(f"🔥 DEBUG: Using sender email: {sender_email}")
        
        client.transactional_emails.send_transac_email(
            html_content=f"""
                <h2>Welcome to Echo Cloud!</h2>
                <p>Your verification code is:</p>
                <h1 style="color: #4F46E5; font-size: 32px; letter-spacing: 5px;">{code}</h1>
                <p>This code expires in 10 minutes.</p>
            """,
            sender=SendTransacEmailRequestSender(
                email=sender_email, 
                name="Echo Cloud"
            ),
            subject="Verify your Echo Cloud account",
            to=[SendTransacEmailRequestToItem(email=to_email)],
        )
        print(f"✅ SUCCESS: Email successfully sent to {to_email}")
        return True
        
    except Exception as e:
        print(f"❌ BREVO EXCEPTION: {type(e).__name__}: {e}")
        return False