import logging
import smtplib
import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import is_password_usable
from django.core.mail import send_mail
from django.db import IntegrityError, connection, transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from .models import EmailCode, MailDelivery, Membership, RegistrationInvitation, VerifiedEmail


LIFETIME = timedelta(minutes=10)
COOLDOWN = timedelta(seconds=60)
PASSWORD_NOTICE = "password_set"
logger = logging.getLogger(__name__)


class CodeError(Exception):
    pass


class InactiveInvitation(CodeError):
    pass


def lock_invitation(invitation_id):
    invitation = RegistrationInvitation.objects.select_for_update().filter(pk=invitation_id).first()
    if not invitation or not invitation.active:
        raise InactiveInvitation()
    return invitation


def institution_email(address):
    return address.rpartition("@")[2] == settings.MAI_EMAIL_DOMAIN


def fingerprint(key, value):
    return salted_hmac(key, value, algorithm="sha256").hexdigest()


def code_digest(challenge, code):
    return fingerprint("club.mail.code", f"{challenge.pk}:{code}")


def delivery_code(challenge):
    # A separate keyed PRF lets the worker reconstruct the same random challenge's
    # code after a restart. Neither the queue nor a DB backup holds a usable OTP.
    value = int(fingerprint("club.mail.delivery.v1", str(challenge.pk)), 16)
    return f"{value % 1000000:06d}"


def send_code(challenge):
    if challenge.purpose == PASSWORD_NOTICE:
        subject = "MAIKoresha — пароль изменён"
        body = "Пароль вашего аккаунта изменён. Если это сделали не вы, восстановите доступ через страницу входа."
    else:
        action = {"login": "входа в клуб", "invite": "регистрации по приглашению", "reset": "восстановления пароля",
                  "reauth": "смены личной почты"}.get(challenge.purpose, "привязки личной почты")
        subject = f"MAIKoresha — код для {action}"
        body = (f"Ваш код для {action}: {delivery_code(challenge)}\nОн действует 10 минут с момента запроса. "
                "Введите его в том же браузере.")
    if not send_mail(
        subject, body, settings.DEFAULT_FROM_EMAIL, [challenge.address],
    ):
        raise OSError("Mail delivery failed")


def expire_registration_passwords():
    EmailCode.objects.filter(created__lte=timezone.now() - LIFETIME).exclude(pending_password="").update(
        digest="", pending_password="",
    )


def notify_password_change(member, address):
    notice = EmailCode.objects.create(member=member, address=address, purpose=PASSWORD_NOTICE)
    if settings.QUEUE_EMAIL:
        MailDelivery.objects.create(challenge=notice, available_at=timezone.now())
    else:
        transaction.on_commit(lambda: send_code(notice), robust=True)


def lock_mail_requests():
    # SQLite uses IMMEDIATE transactions. PostgreSQL needs a lock covering
    # address changes and reservations, including addresses with no rows yet.
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(1280198985, 1)")


def issue(address, purpose, source, member=None, *, pending_password="", invitation_id=None):
    now = timezone.now()
    source = fingerprint("club.mail.source", source)
    with transaction.atomic():
        if purpose == "register" and not Membership.objects.select_for_update(no_key=True).filter(
            pk=member.pk, registration_step=Membership.Step.METHOD, is_active=True, user__is_active=True,
        ).exists():
            raise CodeError("Способ регистрации уже выбран. Вернитесь к регистрации.")
        lock_mail_requests()
        if purpose == "invite":
            lock_invitation(invitation_id)
        EmailCode.objects.filter(created__lt=now - timedelta(days=1)).delete()
        expire_registration_passwords()
        recent = EmailCode.objects.filter(created__gte=now - timedelta(hours=1)).exclude(purpose=PASSWORD_NOTICE)
        by_address = recent.filter(address=address)
        if (by_address.filter(purpose=purpose, created__gt=now - COOLDOWN).exists() or by_address.count() >= 8
                or recent.filter(source=source).count() >= 60):
            raise CodeError("Слишком много запросов. Подождите минуту. Если лимит исчерпан, попробуйте через час.")
        identity = VerifiedEmail.objects.select_related("member__user").filter(address=address).first()
        if purpose == "login":
            member = identity.member if identity else None
            deliver = (member.is_active and member.user.is_active) if member else institution_email(address)
        elif purpose == "invite":
            deliver = not institution_email(address) and (
                identity is None or (identity.member.is_active and identity.member.user.is_active)
            )
        elif purpose == "reset":
            member = identity.member if identity and identity.kind == "personal" else None
            deliver = member and member.is_active and member.user.is_active
        elif purpose == "reauth":
            deliver = identity and identity.member_id == member.pk and member.is_active and member.user.is_active
        elif purpose in {"backup", "register"}:
            deliver = not institution_email(address) and (identity is None or identity.member_id == member.pk)
        else:
            raise ValueError("Unknown email challenge purpose")
        outstanding = EmailCode.objects.filter(purpose=purpose).exclude(digest="", pending_password="")
        if member and purpose in {"reauth", "register", "backup"}:
            outstanding.filter(member=member).update(digest="", pending_password="")
        outstanding.filter(address=address).update(digest="", pending_password="")
        challenge = EmailCode(address=address, purpose=purpose, member=member, source=source, invitation_id=invitation_id,
                              pending_password=pending_password if purpose == "register" else "")
        challenge.digest = code_digest(challenge, delivery_code(challenge)) if deliver else ""
        challenge.save()
        if deliver and settings.QUEUE_EMAIL:
            MailDelivery.objects.create(challenge=challenge, available_at=now)
    if deliver and not settings.QUEUE_EMAIL:
        try:
            send_code(challenge)
        except OSError as exc:
            # Keep the same next step as an ineligible address when SMTP is unavailable.
            logger.warning("Synchronous code delivery failed (%s)", type(exc).__name__)
            EmailCode.objects.filter(pk=challenge.pk).update(digest="", pending_password="")
    return str(challenge.pk)


def deliver_next():
    now = timezone.now()
    # IMMEDIATE transactions serialize claims in SQLite. Release the database
    # before SMTP I/O. A crashed worker's claim expires automatically.
    with transaction.atomic():
        job = (MailDelivery.objects.select_for_update(skip_locked=True, of=("self",)).select_related("challenge")
               .filter(available_at__lte=now).order_by("available_at", "pk").first())
        if not job:
            return False
        challenge = job.challenge
        notification = challenge.purpose == PASSWORD_NOTICE
        deadline = challenge.created + (timedelta(days=1) if notification else LIFETIME)
        if deadline <= now or (not notification and (not challenge.digest or challenge.attempts >= 5)):
            job.delete()
            return True
        if job.tries >= 4:
            EmailCode.objects.filter(pk=challenge.pk).update(digest="", pending_password="")
            job.delete()
            logger.error("Code delivery exhausted its retries")
            return True
        job.tries += 1
        job.available_at = now + timedelta(seconds=max(90, 5 * settings.EMAIL_TIMEOUT))
        job.save(update_fields=["tries", "available_at"])
    claim = MailDelivery.objects.filter(pk=challenge.pk, tries=job.tries)
    try:
        send_code(challenge)
    except OSError as exc:
        permanent = isinstance(exc, smtplib.SMTPResponseException) and 500 <= exc.smtp_code < 600
        if isinstance(exc, smtplib.SMTPRecipientsRefused):
            permanent = bool(exc.recipients) and all(500 <= status < 600 for status, _ in exc.recipients.values())
        retry_at = timezone.now() + timedelta(seconds=10 * 2 ** (job.tries - 1))
        if not permanent and job.tries < 4 and retry_at < deadline:
            claim.update(available_at=retry_at)
            logger.warning("Retrying code delivery after attempt %d (%s)", job.tries, type(exc).__name__)
            return True
        with transaction.atomic():
            if claim.delete()[0]:
                EmailCode.objects.filter(pk=challenge.pk).update(digest="", pending_password="")
        logger.error("Code delivery failed after attempt %d (%s)", job.tries, type(exc).__name__)
    else:
        claim.delete()
    return True


def checked_challenge(challenge_id, purpose, code, **binding):
    """Caller holds a transaction. A rejected guess still spends an attempt."""
    challenge = EmailCode.objects.select_for_update().filter(pk=challenge_id, purpose=purpose, **binding).first()
    if not challenge or not challenge.digest:
        return None
    if challenge.created <= timezone.now() - LIFETIME or challenge.attempts >= 5:
        EmailCode.objects.filter(pk=challenge.pk).update(digest="", pending_password="")
        return None
    if not constant_time_compare(challenge.digest, code_digest(challenge, code)):
        challenge.attempts += 1
        if challenge.attempts == 5:
            challenge.digest = challenge.pending_password = ""
        challenge.save(update_fields=["attempts", "digest", "pending_password"])
        return None
    return challenge


def create_confirmed_member(address, kind, step):
    user = get_user_model().objects.create_user(username=uuid.uuid4().hex, email=address)
    member = Membership.objects.create(user=user, is_active=True, registration_step=step)
    VerifiedEmail.objects.create(member=member, kind=kind, address=address)
    return member


def redeem_invitation(invitation_id, challenge_id, code):
    """Return the new member, or None when the verified address already has an account."""
    with transaction.atomic():
        lock_mail_requests()
        invitation = lock_invitation(invitation_id)
        challenge = checked_challenge(challenge_id, "invite", code, invitation_id=invitation.pk)
        if challenge and not institution_email(challenge.address):
            challenge.digest = ""
            challenge.save(update_fields=["digest"])
            if VerifiedEmail.objects.filter(address=challenge.address).exists():
                return None
            try:
                with transaction.atomic():
                    member = create_confirmed_member(challenge.address, "personal", Membership.Step.PROFILE)
            except IntegrityError:
                if VerifiedEmail.objects.filter(address=challenge.address).exists():
                    return None
                raise
            if not invitation.active:
                raise InactiveInvitation()
            invitation.used_by = member
            invitation.used_at = timezone.now()
            invitation.save(update_fields=["used_by", "used_at"])
            return member
    # Raise outside the transaction so an incorrect guess still costs an attempt.
    raise CodeError("Код неверен или больше не действует. Можно запросить новый.")


def consume(challenge_id, purpose, code, member=None, *, expected_personal=None):
    """Commit attempt counts even when a code is rejected."""
    with transaction.atomic():
        if member:
            Membership.objects.select_for_update(no_key=True).get(pk=member.pk)
        if purpose in {"backup", "register"}:
            lock_mail_requests()
        challenge = checked_challenge(challenge_id, purpose, code)
        if not challenge or (purpose in {"backup", "register", "reauth"} and challenge.member_id != member.pk):
            return None
        EmailCode.objects.filter(pk=challenge.pk).update(digest="", pending_password="")
        identity = VerifiedEmail.objects.select_for_update().filter(address=challenge.address).first()
        if purpose == "login" and challenge.member_id is None:
            if identity or not institution_email(challenge.address):
                return None
            return create_confirmed_member(challenge.address, "mai", Membership.Step.METHOD).user
        active = Membership.objects.select_related("user").filter(
            pk=challenge.member_id, is_active=True, user__is_active=True,
        ).first()
        if not active:
            return None
        if purpose in {"login", "reauth"}:
            return active.user if identity and identity.member_id == active.pk else None
        if purpose not in {"backup", "register"} or (
            purpose == "register" and (not challenge.pending_password or not is_password_usable(challenge.pending_password))
        ):
            return None
        if identity and identity.member_id != active.pk:
            return None
        previous = active.emails.filter(kind="personal").values_list("address", flat=True).first()
        if purpose == "backup" and previous != expected_personal:
            return None
        try:
            with transaction.atomic():
                VerifiedEmail.objects.update_or_create(member=active, kind="personal", defaults={"address": challenge.address})
        except IntegrityError:
            # A different membership confirmed this address concurrently.
            return None
        if previous and previous != challenge.address:
            EmailCode.objects.filter(member=active, address=previous, purpose__in=("reset", "login", "reauth")).update(digest="")
        if purpose == "register":
            active.user.password = challenge.pending_password
            active.user.save(update_fields=["password"])
        return active.user
