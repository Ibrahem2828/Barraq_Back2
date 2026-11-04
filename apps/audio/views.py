from rest_framework import mixins, permissions, viewsets

from apps.common.params import parse_int_param, parse_uuid_param

from .models import Transcription
from .serializers import TranscriptionSerializer


class TranscriptionViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = TranscriptionSerializer

    def get_queryset(self):
        queryset = Transcription.objects.filter(user=self.request.user).select_related('project', 'source')
        source = parse_int_param(self.request.query_params, 'source')
        project = parse_uuid_param(self.request.query_params, 'project')
        if source:
            queryset = queryset.filter(source_id=source)
        if project:
            queryset = queryset.filter(project__public_id=project)
        return queryset
