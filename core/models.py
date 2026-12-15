from django.db import models
from django.contrib.auth.models import AbstractUser

class Empresa(models.Model):
    nome = models.CharField(max_length=255)
    ativo = models.BooleanField(default=True)

    def __str__(self):
        return self.nome

class Fila(models.Model):
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE)
    nome = models.CharField(max_length=255)
    prefixo = models.CharField(max_length=10)
    numero_inicial = models.IntegerField(default=1)
    emite_normal = models.BooleanField(default=True)
    emite_preferencial = models.BooleanField(default=False)
    emite_preferencial_80 = models.BooleanField(default=False)
    ativo = models.BooleanField(default=True)

    def __str__(self):
        return self.nome

class Usuario(AbstractUser):
    # --- MUDANÇA AQUI: Novos perfis definidos ---
    PERFIL_CHOICES = (
        ('RECEPCIONISTA', 'Recepcionista'),
        ('CONSULTORIO', 'Consultório Médico'),
        ('ADMINISTRATIVO', 'Administrativo (Gerência)'),
        ('FULL', 'Gestor de TI (Superusuário)'),
    )
    empresa = models.ForeignKey(Empresa, on_delete=models.SET_NULL, null=True, blank=True)
    cpf = models.CharField(max_length=14, unique=True, null=True, blank=True)
    data_nascimento = models.DateField(null=True, blank=True)
    perfil = models.CharField(max_length=20, choices=PERFIL_CHOICES, default='PADRAO')
    precisa_alterar_senha = models.BooleanField(default=True)

    def __str__(self):
        return self.username

class Senha(models.Model):
    PRIORIDADE_CHOICES = (
        ('N', 'Normal'),
        ('P', 'Preferencial'),
        ('P80', 'Preferencial 80+'),
    )
    # --- MUDANÇA AQUI: Novos Status para o Fluxo Médico ---
    STATUS_CHOICES = (
        ('EMITIDA', 'Emitida (Aguardando Recepção)'),
        ('CHAMADA', 'Chamada (Painel Recepção)'),
        ('AGUARDANDO', 'Aguardando Médico (Sala de Espera)'), 
        ('CHAMADA_NOMINAL', 'Chamada Nominal (Painel Médico)'),
        ('FINALIZADA', 'Atendimento Finalizado'),
        ('NAO_COMPARECEU', 'Paciente não Compareceu'),
        ('EXCLUIDA', 'Excluída'),
    )
    
    fila = models.ForeignKey(Fila, on_delete=models.CASCADE)
    numero_sequencial = models.IntegerField()
    codigo_impresso = models.CharField(max_length=20)
    prioridade = models.CharField(max_length=3, choices=PRIORIDADE_CHOICES)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='EMITIDA') # Aumentei max_length
    data_emissao = models.DateTimeField(auto_now_add=True)
    
    # Horários de controle
    data_chamada = models.DateTimeField(null=True, blank=True)
    data_encaminhamento = models.DateTimeField(null=True, blank=True) # Novo: Quando saiu da recepção
    data_conclusao = models.DateTimeField(null=True, blank=True)
    
    nome_paciente = models.CharField(max_length=255, null=True, blank=True)
    
    # Quem fez o que
    usuario_recepcao = models.ForeignKey(Usuario, related_name='senhas_recepcionadas', on_delete=models.SET_NULL, null=True, blank=True)
    usuario_atendimento = models.ForeignKey(Usuario, related_name='senhas_atendidas', on_delete=models.SET_NULL, null=True, blank=True)
    usuario_exclusao = models.ForeignKey(Usuario, related_name='senhas_excluidas', on_delete=models.SET_NULL, null=True, blank=True)
    
    justificativa_exclusao = models.TextField(null=True, blank=True)
    local_chamada = models.CharField(max_length=50, null=True, blank=True)

    def __str__(self):
        return self.codigo_impresso


class ConfiguracaoPainel(models.Model):
    MODO_CHOICES = (
        ('TELA_CHEIA', 'Tela Cheia (Padrão)'),
        ('TELA_DIVIDIDA', 'Tela Dividida (50% / 50%)'),
    )
    ORIGEM_VIDEO_CHOICES = (
        ('YOUTUBE', 'Link do YouTube'),
        ('LOCAL_SERVIDOR', 'Vídeo Enviado ao Servidor'),
        ('LOCAL_MAQUINA', 'Arquivo Local no Computador da TV'),
    )

    empresa = models.OneToOneField(Empresa, on_delete=models.CASCADE, related_name='config_painel')
    modo_exibicao = models.CharField(max_length=20, choices=MODO_CHOICES, default='TELA_CHEIA')
    origem_video = models.CharField(max_length=20, choices=ORIGEM_VIDEO_CHOICES, default='YOUTUBE')
    youtube_url = models.CharField(max_length=500, null=True, blank=True)
    video_arquivo = models.FileField(upload_to='videos_painel/', null=True, blank=True)
    video_mutado = models.BooleanField(default=True)
    video_loop = models.BooleanField(default=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Configuração do Painel'
        verbose_name_plural = 'Configurações dos Painéis'

    def __str__(self):
        return f"Painel - {self.empresa.nome} ({self.get_modo_exibicao_display()})"