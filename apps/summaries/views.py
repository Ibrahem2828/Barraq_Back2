from rest_framework import mixins, permissions, viewsets

from apps.common.params import parse_int_param, parse_uuid_param

from .models import Summary
from .serializers import SummarySerializer


class SummaryViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = SummarySerializer

    def get_queryset(self):
        queryset = Summary.objects.filter(user=self.request.user).select_related(
            'project', 'source', 'collection',
        )
        source = parse_int_param(self.request.query_params, 'source')
        collection = parse_int_param(self.request.query_params, 'collection')
        project = parse_uuid_param(self.request.query_params, 'project')
        if source:
            queryset = queryset.filter(source_id=source)
        if collection:
            queryset = queryset.filter(collection_id=collection)
        if project:
            queryset = queryset.filter(project__public_id=project)
        return queryset
