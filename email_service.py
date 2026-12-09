import os
import secrets
import brevo_python
from brevo_python.api import transactional_emails_api
from brevo_python.models import SendSmtpEmail, SendSmtpEmailSender, SendSmtpEmailTo
from dotenv import load_dotenv

load_dotenv()

def generate_verification_code() -> str:
    """Generate a 6-digit verification code"""
    return ''.join([str(secrets.randbelow(10)) for _ in range(6)])

def send_verification_email(to_email: str, code: str) -> bool:
    """Send a verification email with the code using Brevo"""
    try:
        # 1. Configure API key
        configuration = brevo_python.Configuration()
        configuration.api_key['api-key'] = os.getenv("BREVO_API_KEY")
        
        # 2. Initialize the API client
        api_client = brevo_python.ApiClient(configuration)
        api_instance = transactional_emails_api.TransactionalEmailsApi(api_client)
        
        # 3. Define the email content
        # IMPORTANT: Replace "your_verified_email@example.com" with the email you verified in Brevo Step 1!
        sender = SendSmtpEmailSender(name="Echo Cloud", email="ad.rassoul110@gmail.com")
        to = [SendSmtpEmailTo(email=to_email)]
        
        smtp_email = SendSmtpEmail(
            sender=sender,
            to=to,
            subject="Verify your Echo Cloud account",
            html_content=f"""
                <h2>Welcome to Echo Cloud!</h2>
                <p>Your verification code is:</p>
                <h1 style="color: #4F46E5; font-size: 32px; letter-spacing: 5px;">{code}</h1>
                <p>This code expires in 10 minutes.</p>
                <p>If you didn't request this, please ignore this email.</p>
            """
        )
        
        # 4. Send the email
        api_instance.send_transac_email(smtp_email)
        print(f"✅ Email successfully sent to {to_email}")
        return True
        
    except Exception as e:
        print(f"❌ Brevo Email Error: {e}")
        return False