<template>
  <v-dialog :value="value" max-width="560" persistent>
    <v-card>
      <v-card-title>Share order # {{ order.id }}</v-card-title>

      <v-tabs v-model="selTab" grow color="secondary">
        <v-tab href="#email" :disabled="busy">
          <v-icon left small>mdi-email-outline</v-icon> Email
        </v-tab>
        <v-tab href="#whatsapp" :disabled="busy">
          <v-icon left small>mdi-whatsapp</v-icon> WhatsApp
        </v-tab>
        <v-tab href="#link" :disabled="busy">
          <v-icon left small>mdi-link-variant</v-icon> Public link
        </v-tab>
      </v-tabs>
      <v-divider />

      <v-tabs-items v-model="selTab">
        <!-- Envío por correo -->
        <v-tab-item value="email">
          <v-card-text class="pt-5">
            <v-form ref="form" @submit.prevent="send">
              <v-text-field
                v-model="selSendTo"
                label="Send to"
                prepend-inner-icon="mdi-email-outline"
                hint="Separate multiple addresses with commas"
                :rules="[rules.required, rules.emails]"
                :disabled="sending"
                outlined
                dense
              />
            </v-form>
            <div class="text-subtitle-2 mb-2">Send</div>
            <v-btn-toggle v-model="selContent" multiple color="secondary">
              <v-btn
                v-for="c in contentOptions"
                :key="c.value"
                :value="c.value"
                :disabled="sending || (c.value === 'link' && !linkActive)"
                small
              >
                <v-icon left small>{{ c.icon }}</v-icon>
                {{ c.text }}
              </v-btn>
            </v-btn-toggle>
            <div v-if="!linkActive" class="text-caption text--secondary mt-1">
              Link requires an active public link (see the Public link tab).
            </div>
            <v-switch
              v-model="selIncludeImages"
              inset
              color="secondary"
              label="Include product images"
              :disabled="sending || !selFiles.length"
              hide-details
            />
          </v-card-text>
          <v-card-actions>
            <v-spacer />
            <v-btn text :disabled="busy" @click="skip">{{ skipText }}</v-btn>
            <v-btn
              color="secondary"
              :loading="sending"
              :disabled="!selContent.length"
              @click="send"
            >
              <v-icon left>mdi-email-fast-outline</v-icon>
              Send
            </v-btn>
          </v-card-actions>
        </v-tab-item>

        <!-- WhatsApp -->
        <v-tab-item value="whatsapp">
          <v-card-text class="pt-5">
            <v-text-field
              v-model="selPhone"
              label="Phone (optional)"
              prepend-inner-icon="mdi-whatsapp"
              hint="With country code, e.g. 5215512345678. Leave empty to pick the contact in WhatsApp"
              persistent-hint
              type="tel"
              :disabled="waBusy"
              outlined
              dense
            />
            <div class="text-subtitle-2 mb-2 mt-2">Share</div>
            <v-btn-toggle v-model="selContent" multiple color="secondary">
              <v-btn
                v-for="c in contentOptions"
                :key="c.value"
                :value="c.value"
                :disabled="waBusy || (c.value === 'link' && !linkActive)"
                small
              >
                <v-icon left small>{{ c.icon }}</v-icon>
                {{ c.text }}
              </v-btn>
            </v-btn-toggle>
            <div v-if="!linkActive" class="text-caption text--secondary mt-1">
              Link requires an active public link (see the Public link tab).
            </div>
            <v-switch
              v-model="selIncludeImages"
              inset
              color="secondary"
              label="Include product images"
              :disabled="waBusy || !selFiles.length"
              hide-details
            />
            <div
              v-if="selFiles.length"
              class="text-caption text--secondary mt-4"
            >
              <template v-if="filesShareable">
                Files are shared through your device's share sheet: choose
                WhatsApp and the contact there.
              </template>
              <template v-else>
                This browser cannot share files directly: they will be
                downloaded so you can attach them in WhatsApp.
              </template>
            </div>
          </v-card-text>
          <v-card-actions>
            <v-spacer />
            <v-btn text :disabled="busy" @click="skip">{{ skipText }}</v-btn>
            <v-btn
              color="secondary"
              :loading="waBusy"
              :disabled="!selContent.length"
              @click="shareWhatsapp"
            >
              <v-icon left>mdi-whatsapp</v-icon>
              {{ waFiles.length ? 'Open WhatsApp' : 'Share' }}
            </v-btn>
          </v-card-actions>
        </v-tab-item>

        <!-- Enlace público -->
        <v-tab-item value="link">
          <v-card-text class="pt-5">
            <div class="text-body-2 mb-4">
              Anyone with this link can view the order and download it (PDF,
              Excel and images) without logging in. Customer contact data is not
              shown.
            </div>

            <v-alert v-if="isCancelled" type="warning" dense outlined>
              Cancelled orders cannot be shared.
            </v-alert>

            <template v-else-if="hasLink">
              <v-text-field
                :value="publicLink"
                label="Link"
                readonly
                outlined
                dense
                hide-details
                append-icon="mdi-content-copy"
                @click:append="copyLink"
                @focus="$event.target.select()"
              />
              <div class="d-flex align-center mt-2">
                <v-chip x-small label dark :color="isExpired ? 'red' : 'green'">
                  {{ isExpired ? 'Expired' : 'Active' }}
                </v-chip>
                <span class="text-caption ml-2">
                  {{ isExpired ? 'Expired on' : 'Valid until' }}
                  {{ formatDateTime(link.public_token_expires_at) }}
                </span>
              </div>
            </template>

            <div v-else class="text--secondary">
              This order has no public link.
            </div>
          </v-card-text>
          <v-card-actions>
            <v-btn
              v-if="hasLink"
              text
              color="error"
              :loading="linkBusy === 'revoke'"
              :disabled="busy"
              @click="revoke"
            >
              Revoke
            </v-btn>
            <v-spacer />
            <v-btn text :disabled="busy" @click="skip">Close</v-btn>
            <v-btn
              v-if="!isCancelled"
              text
              color="primary"
              :loading="linkBusy === 'issue'"
              :disabled="busy"
              @click="issue"
            >
              {{ hasLink ? 'Renew' : 'Generate link' }}
            </v-btn>
            <v-btn
              v-if="hasLink && !isCancelled"
              color="primary"
              depressed
              :disabled="isExpired"
              @click="copyLink"
            >
              <v-icon left>mdi-content-copy</v-icon> Copy
            </v-btn>
          </v-card-actions>
        </v-tab-item>
      </v-tabs-items>
    </v-card>
  </v-dialog>
</template>

<script>
import { mapActions } from 'vuex'
import saveAs from 'file-saver'
import { EMAIL_CONTENT_OPTIONS, attachmentTypes } from '@/utils/orderEmail'
import {
  canShareFileTypes,
  orderMessage,
  whatsappUrl,
} from '@/utils/orderWhatsapp'

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/

// Destinatarios separados por coma o punto y coma
function splitEmails(value) {
  return (value || '')
    .split(/[,;]/)
    .map((e) => e.trim())
    .filter(Boolean)
}

// Combinaciones de archivos que el navegador rechazó al compartir
// (p. ej. Chrome no admite .xlsx aunque canShare() diga que sí).
// Se conserva durante la sesión aunque se cierre el diálogo.
const UNSHAREABLE = new Set()

function filesKey(types) {
  return [...types].sort().join(',')
}

function linkFromOrder(order) {
  return {
    public_token: order?.public_token || null,
    public_token_expires_at: order?.public_token_expires_at || null,
  }
}

// Diálogo para compartir una orden: correo, WhatsApp y enlace público.
// Eventos:
//   sent / error  -> resultado del envío de correo (el diálogo se cierra)
//   skipped       -> se cerró sin enviar correo
//   notify        -> (texto, color) mensajes de las pestañas de WhatsApp
//                    y de enlace
export default {
  name: 'OrderShareDialog',
  props: {
    value: { type: Boolean, default: false },
    order: { type: Object, default: () => ({}) },
    // Pestaña inicial al abrir: 'email' | 'whatsapp' | 'link'
    tab: { type: String, default: 'email' },
    attachments: { type: String, default: 'pdf' },
    includeImages: { type: Boolean, default: false },
    sendTo: { type: String, default: '' },
    skipText: { type: String, default: 'Do not send' },
  },

  data() {
    return {
      selTab: this.tab,
      sending: false,
      linkBusy: '',
      now: Date.now(),
      // Copia local del enlace: la orden puede no estar en el store
      // (p. ej. recién creada en el checkout)
      link: linkFromOrder(this.order),
      // Contenido a enviar: 'pdf', 'xlsx' y/o 'link'
      selContent: attachmentTypes(this.attachments),
      selIncludeImages: this.includeImages,
      selSendTo: this.sendTo,
      // WhatsApp: teléfono destino y archivos ya preparados para compartir
      selPhone: this.order?.customer_cel || '',
      waBusy: false,
      waFiles: [],
      unshareable: [...UNSHAREABLE],
      contentOptions: EMAIL_CONTENT_OPTIONS,
      rules: {
        required: (v) => splitEmails(v).length > 0 || 'Enter an email address',
        emails: (v) =>
          splitEmails(v).every((e) => EMAIL_RE.test(e)) ||
          'Invalid email address',
      },
    }
  },

  computed: {
    busy() {
      return this.sending || this.waBusy || Boolean(this.linkBusy)
    },
    // El navegador puede compartir los archivos seleccionados (Web Share API)
    filesShareable() {
      return (
        !this.unshareable.includes(filesKey(this.selFiles)) &&
        canShareFileTypes(this.selFiles)
      )
    },
    hasLink() {
      return Boolean(this.link.public_token)
    },
    isCancelled() {
      return this.order.status === 'cancelled'
    },
    // Enlace que se puede enviar por correo
    linkActive() {
      return this.hasLink && !this.isExpired && !this.isCancelled
    },
    // Archivos adjuntos seleccionados (sin el enlace)
    selFiles() {
      return this.selContent.filter((c) => c !== 'link')
    },
    isExpired() {
      const expires = this.link.public_token_expires_at
      return Boolean(expires) && new Date(expires).getTime() <= this.now
    },
    publicLink() {
      if (!this.hasLink || !process.client) return ''
      return `${window.location.origin}/portal/shared-order/${this.link.public_token}`
    },
  },

  watch: {
    // Si el enlace se revoca o vence, deja de poder enviarse
    linkActive(active) {
      if (!active) this.selContent = this.selContent.filter((c) => c !== 'link')
    },
    // Los archivos preparados dejan de valer si cambia la selección
    selContent() {
      this.waFiles = []
    },
    selIncludeImages() {
      this.waFiles = []
    },
    // Al abrir, parte de la configuración de SaleApp y del estado de la orden
    value(open) {
      if (!open) return
      this.selTab = this.tab
      this.selContent = attachmentTypes(this.attachments)
      this.selIncludeImages = this.includeImages
      this.selSendTo = this.sendTo
      this.selPhone = this.order?.customer_cel || ''
      this.waFiles = []
      this.link = linkFromOrder(this.order)
      this.now = Date.now()
      this.$nextTick(() => this.$refs.form?.resetValidation())
    },
  },

  methods: {
    ...mapActions('saleapp/orders', [
      'sendOrderEmail',
      'fetchOrderFiles',
      'issuePublicLink',
      'revokePublicLink',
    ]),

    // ---- Correo ----
    async send() {
      if (!this.selContent.length || !this.$refs.form.validate()) return
      // Revisa la vigencia al momento de enviar
      this.now = Date.now()
      if (this.selContent.includes('link') && !this.linkActive) {
        this.$emit('notify', 'The public link is no longer active', 'warning')
        return
      }

      this.sending = true
      try {
        await this.sendOrderEmail({
          orderid: this.order.id,
          attachments: this.selFiles,
          includeImages: this.selIncludeImages,
          includeLink: this.selContent.includes('link'),
          sendto: splitEmails(this.selSendTo).join(', '),
        })
        this.close('sent')
      } catch (error) {
        this.close('error', error)
      } finally {
        this.sending = false
      }
    },

    skip() {
      this.close('skipped')
    },

    close(event, payload) {
      this.$emit('input', false)
      this.$emit(event, payload)
    },

    // ---- WhatsApp ----
    // Solo enlace: abre el chat con el mensaje escrito (wa.me).
    // Con archivos: hoja de compartir del sistema; si el navegador no la
    // soporta, se descargan y se abre WhatsApp para adjuntarlos a mano.
    async shareWhatsapp() {
      if (!this.selContent.length) return
      // Revisa la vigencia al momento de compartir
      this.now = Date.now()
      const withLink = this.selContent.includes('link')
      if (withLink && !this.linkActive) {
        this.$emit('notify', 'The public link is no longer active', 'warning')
        return
      }

      const text = orderMessage(this.order, withLink ? this.publicLink : '')
      const shareable = this.selFiles.length && this.filesShareable

      // wa.me se abre antes de cualquier espera: después el navegador
      // bloquearía la ventana emergente
      if (!shareable) {
        window.open(whatsappUrl(this.selPhone, text), '_blank', 'noopener')
        if (!this.selFiles.length) return
      }

      // Si hay que descargar, la espera puede agotar el gesto del usuario
      const fetched = !this.waFiles.length
      if (fetched) {
        this.waBusy = true
        try {
          this.waFiles = await this.fetchOrderFiles({
            orderid: this.order.id,
            types: this.selFiles,
            includeImages: this.selIncludeImages,
          })
        } catch (error) {
          const detail = error?.response?.data?.error || error.message
          this.$emit(
            'notify',
            `Could not get the order files: ${detail}`,
            'error'
          )
          return
        } finally {
          this.waBusy = false
        }
      }

      if (!shareable) {
        this.downloadWaFiles()
        return
      }

      try {
        await navigator.share({ files: this.waFiles, text })
        this.waFiles = []
      } catch (error) {
        // El usuario cerró la hoja de compartir
        if (error.name === 'AbortError') return
        if (error.name === 'NotAllowedError') {
          // La descarga tardó y el navegador ya no considera vigente el toque:
          // los archivos quedan listos y el siguiente toque comparte al instante
          if (fetched) {
            this.$emit(
              'notify',
              'Files ready: tap "Open WhatsApp" to share them',
              'info'
            )
            return
          }
          // El toque era vigente: el navegador no admite compartir estos
          // tipos de archivo. Se recuerda y se descargan para adjuntarlos.
          const key = filesKey(this.selFiles)
          UNSHAREABLE.add(key)
          this.unshareable = [...UNSHAREABLE]
          window.open(whatsappUrl(this.selPhone, text), '_blank', 'noopener')
          this.downloadWaFiles()
          return
        }
        this.waFiles = []
        this.$emit('notify', `Could not share: ${error.message}`, 'error')
      }
    },

    // Descarga los archivos preparados para adjuntarlos a mano en WhatsApp
    downloadWaFiles() {
      this.waFiles.forEach((file) => saveAs(file, file.name))
      this.waFiles = []
      this.$emit(
        'notify',
        'Files downloaded: attach them in the WhatsApp chat',
        'info'
      )
    },

    // ---- Enlace público ----
    async issue() {
      const renew = this.hasLink
      const ok = await this.runLink('issue', () =>
        this.issuePublicLink(this.order.id)
      )
      if (!ok) return
      this.$emit(
        'notify',
        renew ? 'Public link renewed' : 'Public link generated',
        'success'
      )
    },

    async revoke() {
      const ok = await this.runLink('revoke', () =>
        this.revokePublicLink(this.order.id)
      )
      if (!ok) return
      this.$emit('notify', 'Public link revoked', 'success')
    },

    // Ejecuta la acción y actualiza la copia local del enlace;
    // devuelve false (y avisa) si falla
    async runLink(kind, fn) {
      this.linkBusy = kind
      try {
        this.link = linkFromOrder(await fn())
        this.now = Date.now()
        return true
      } catch (error) {
        const detail = error?.response?.data?.error || error.message
        this.$emit('notify', `Public link error: ${detail}`, 'error')
        return false
      } finally {
        this.linkBusy = ''
      }
    },

    async copyLink() {
      try {
        await navigator.clipboard.writeText(this.publicLink)
        this.$emit('notify', 'Link copied to clipboard', 'success')
      } catch (error) {
        this.$emit('notify', 'Could not copy the link', 'error')
      }
    },

    formatDateTime(value) {
      if (!value) return '—'
      return new Date(value).toLocaleString([], {
        dateStyle: 'medium',
        timeStyle: 'short',
      })
    },
  },
}
</script>
