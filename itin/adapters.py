from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.account.adapter import DefaultAccountAdapter
from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from allauth.socialaccount.models import SocialAccount
from django.contrib import messages
import logging

User = get_user_model()
logger = logging.getLogger(__name__)


class CustomAccountAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request):
        """
        Zakáže klasickou registraci - pouze přes Entra!
        """
        return False


class CustomSocialAccountAdapter(DefaultSocialAccountAdapter):
    def _get_email_from_sociallogin(self, sociallogin):
        """
        Helper metoda pro získání emailu z různých zdrojů.
        Email NEMUSÍ být unikátní - použijeme preferred_username.
        """
        extra_data = sociallogin.account.extra_data
        
        # 1. Zkusíme email_addresses
        if sociallogin.email_addresses:
            return sociallogin.email_addresses[0].email
        
        # 2. Zkusíme extra_data - různé zdroje
        if 'userinfo' in extra_data and 'email' in extra_data['userinfo']:
            return extra_data['userinfo']['email']
        
        if 'id_token' in extra_data and 'email' in extra_data['id_token']:
            return extra_data['id_token']['email']
        
        if 'email' in extra_data:
            return extra_data['email']
        
        # 3. Použij preferred_username jako email (může být username bez @)
        preferred_username = None
        if 'id_token' in extra_data and 'preferred_username' in extra_data['id_token']:
            preferred_username = extra_data['id_token']['preferred_username']
        elif 'preferred_username' in extra_data:
            preferred_username = extra_data['preferred_username']
        
        return preferred_username

    def _get_username_from_sociallogin(self, sociallogin):
        """
        Helper pro získání username - CELÝ preferred_username (unikátní identifikátor).
        """
        extra_data = sociallogin.account.extra_data
        
        if 'id_token' in extra_data and 'preferred_username' in extra_data['id_token']:
            return extra_data['id_token']['preferred_username']
        elif 'preferred_username' in extra_data:
            return extra_data['preferred_username']
        
        # Fallback na email
        return self._get_email_from_sociallogin(sociallogin)

    def pre_social_login(self, request, sociallogin):
        """
        Invoked just after a user successfully authenticates via a social provider.
        Propojujeme podle USERNAME (preferred_username), ne podle emailu!
        """
        logger.debug("=== PRE_SOCIAL_LOGIN ===")
        logger.debug(f"is_existing: {sociallogin.is_existing}")
        
        if sociallogin.is_existing:
            logger.debug("User already exists, returning")
            return

        uid = sociallogin.account.uid
        provider = sociallogin.account.provider
        
        logger.debug(f"UID: {uid}, Provider: {provider}")
        
        # Zkontrolujeme podle UID
        try:
            social_account = SocialAccount.objects.get(provider=provider, uid=uid)
            logger.debug("Found existing social account, connecting")
            sociallogin.connect(request, social_account.user)
            return
        except SocialAccount.DoesNotExist:
            logger.debug("No existing social account found")
            pass

        # Zkusíme najít podle USERNAME (preferred_username)
        username = self._get_username_from_sociallogin(sociallogin)
        logger.debug(f"Username from preferred_username: {username}")
        
        if not username:
            logger.debug("No username found, returning")
            return

        try:
            user = User.objects.get(username=username)
            logger.debug("Found user by username, connecting")
            sociallogin.connect(request, user)
            
            messages.success(
                request,
                f"Váš existující účet ({username}) byl úspěšně propojen s UJF Identity (Entra ID). "
                f"Příště se můžete přihlásit jen přes UJF Identity."
            )
            request.session['_social_account_connected'] = True
        except User.DoesNotExist:
            logger.debug("User does not exist, will auto-signup")
            pass

    def save_user(self, request, sociallogin, form=None):
        """
        Volá se při vytvoření nového uživatele přes social login.
        """
        logger.debug("=== SAVE_USER ===")
        user = super().save_user(request, sociallogin, form)
        logger.debug(f"User saved: username={user.username}, email={user.email}")
        
        if not request.session.get('_social_account_connected'):
            name = f"{user.first_name} {user.last_name}".strip() or user.username
            
            messages.success(
                request,
                f"Vítejte! Váš nový účet byl vytvořen s následujícími údaji:\n"
                f"• Jméno: {name}\n"
                f"• Username: {user.username}\n"
                f"• Propojeno s: UJF Identity (Entra ID)"
            )
        else:
            request.session.pop('_social_account_connected', None)
        
        return user

    def populate_user(self, request, sociallogin, data):
        """
        Naplní data nového uživatele z informací ze social providera.
        """
        logger.debug("=== POPULATE_USER ===")
        
        user = super().populate_user(request, sociallogin, data)
        extra_data = sociallogin.account.extra_data
        
        # Username - CELÝ preferred_username (unikátní)
        if not user.username:
            user.username = self._get_username_from_sociallogin(sociallogin)
            logger.debug(f"Set username: {user.username}")
        
        # Email - může být neúplný nebo duplikát
        if not user.email:
            user.email = self._get_email_from_sociallogin(sociallogin)
            logger.debug(f"Set email: {user.email}")
        
        # Jméno a příjmení - zkusíme userinfo i id_token
        if not user.first_name:
            if 'userinfo' in extra_data and 'given_name' in extra_data['userinfo']:
                user.first_name = extra_data['userinfo']['given_name']
            elif 'id_token' in extra_data and 'given_name' in extra_data['id_token']:
                user.first_name = extra_data['id_token']['given_name']
            elif 'given_name' in extra_data:
                user.first_name = extra_data['given_name']
        
        if not user.last_name:
            if 'userinfo' in extra_data and 'family_name' in extra_data['userinfo']:
                user.last_name = extra_data['userinfo']['family_name']
            elif 'id_token' in extra_data and 'family_name' in extra_data['id_token']:
                user.last_name = extra_data['id_token']['family_name']
            elif 'family_name' in extra_data:
                user.last_name = extra_data['family_name']
        
        # Fallback: celé jméno
        if not user.first_name and not user.last_name:
            name = None
            if 'userinfo' in extra_data and 'name' in extra_data['userinfo']:
                name = extra_data['userinfo']['name']
            elif 'id_token' in extra_data and 'name' in extra_data['id_token']:
                name = extra_data['id_token']['name']
            elif 'name' in extra_data:
                name = extra_data['name']
            
            if name:
                name_parts = name.split(' ', 1)
                user.first_name = name_parts[0]
                if len(name_parts) > 1:
                    user.last_name = name_parts[1]
        
        logger.debug(f"Populated user: username={user.username}, email={user.email}, name={user.first_name} {user.last_name}")
        return user

    def is_auto_signup_allowed(self, request, sociallogin):
        """
        Automatický signup bez ptaní - VŽDY True.
        """
        logger.debug("=== IS_AUTO_SIGNUP_ALLOWED ===")
        
        # Ujistíme se, že máme email pro allauth
        if not sociallogin.email_addresses:
            email = self._get_email_from_sociallogin(sociallogin)
            if email:
                from allauth.account.models import EmailAddress as EmailAddressModel
                email_obj = EmailAddressModel(email=email, verified=True, primary=True)
                sociallogin.email_addresses = [email_obj]
                logger.debug(f"Added email to sociallogin: {email}")
        
        logger.debug("Returning: True")
        return True
    
    def is_open_for_signup(self, request, sociallogin):
        """
        Signup přes Entra je vždy povolený.
        """
        logger.debug("=== IS_OPEN_FOR_SIGNUP (social) ===")
        return True
