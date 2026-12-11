from django.db import models

# Create your models here.


class TiktokToken(models.Model):
    """Model for TikTok Token Storage."""

    token = models.CharField(max_length=1000)
    refresh_token = models.CharField(max_length=1000)
    expires_in = models.IntegerField()
    date = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"TiktokToken (updated {self.date})"


class InstaToken(models.Model):
    """Model for Instagram Token Storage. Multiple rows per account may
    exist; the most recently updated one is the active token."""

    token = models.CharField(max_length=1000)
    expires_in = models.IntegerField()
    date = models.DateTimeField(auto_now=True)
    account = models.CharField(max_length=100, default="volksverpetzer", db_index=True)

    def __str__(self) -> str:
        return f"InstaToken ({self.account})"


class MirroredReel(models.Model):
    """An Instagram Reel whose video was copied to the Bunny video storage
    zone, so the feed can hand out a stable Bunny link instead of Meta's
    expiring one."""

    account = models.CharField(max_length=100)
    post_id = models.CharField(max_length=100)
    path = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["account", "post_id"], name="unique_mirrored_reel"
            )
        ]

    def __str__(self) -> str:
        return f"MirroredReel ({self.account}/{self.post_id})"


class ReelCopyFailure(models.Model):
    """A Reel whose copy to the Bunny video storage zone failed. Feed builds
    wait longer after each failure before trying it again, so a Reel that
    never copies doesn't take an upload slot on every build. Deleted once the
    copy succeeds."""

    account = models.CharField(max_length=100)
    post_id = models.CharField(max_length=100)
    failures = models.PositiveIntegerField(default=0)
    last_failed_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["account", "post_id"], name="unique_reel_copy_failure"
            )
        ]

    def __str__(self) -> str:
        return f"ReelCopyFailure ({self.account}/{self.post_id}, {self.failures}x)"
