from django.db import models


class Server(models.Model):
    hostname = models.CharField(max_length=255, unique=True)
    system = models.CharField(max_length=32)


class Destination(models.Model):
    server = models.ForeignKey(Server, on_delete=models.PROTECT)
    directory = models.TextField(unique=True)
    snapshot = models.CharField(max_length=64, blank=True)
    verified = models.BooleanField(default=False)
