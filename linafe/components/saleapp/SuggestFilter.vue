<template>
  <v-autocomplete
    :value="value"
    :items="options"
    :search-input="search"
    :loading="loading"
    :no-data-text="noDataText"
    :menu-props="menuProps"
    item-text="name"
    item-value="name"
    :label="label"
    :placeholder="placeholder"
    autocomplete="off"
    multiple
    no-filter
    clearable
    dense
    :hint="hint"
    persistent-hint
    :hide-details="!hint"
    @input="$emit('input', $event || [])"
    @update:search-input="$emit('update:search', $event)"
  >
    <template v-slot:selection="{ item, index }">
      <v-chip
        v-if="index < visibleChips"
        small
        close
        @click:close="remove(item.name)"
      >
        <span class="suggest-chip-text">{{ item.name }}</span>
      </v-chip>
      <span v-if="index === visibleChips" class="grey--text text-caption">
        (+{{ value.length - visibleChips }} more)
      </span>
    </template>
    <template v-slot:item="{ item, attrs, on }">
      <v-list-item v-bind="attrs" v-on="on">
        <template v-slot:default="{ active }">
          <v-list-item-action class="mr-3">
            <v-checkbox :input-value="active" dense hide-details readonly />
          </v-list-item-action>
          <v-list-item-content>
            <v-list-item-title>{{ item.name }}</v-list-item-title>
            <v-list-item-subtitle v-if="item.products">
              {{ item.products }}
              {{ item.products === 1 ? 'product' : 'products' }}
            </v-list-item-subtitle>
          </v-list-item-content>
        </template>
      </v-list-item>
    </template>
  </v-autocomplete>
</template>

<script>
const SEARCH_MIN_LENGTH = 2
const SEARCH_DELAY = 300

// Multi-select filter with backend suggestions. When nothing is selected,
// the typed text (exposed through `search.sync`) is used as a "contains" filter.
export default {
  props: {
    value: { type: Array, default: () => [] },
    field: { type: String, required: true },
    label: { type: String, required: true },
    placeholder: { type: String, default: '' },
    search: { type: String, default: null },
  },

  data() {
    return {
      results: [],
      loading: false,
      failed: false,
      requestId: 0,
      timer: null,
    }
  },

  computed: {
    options() {
      // Selected values stay in the list so their chips survive new searches.
      const selectedNames = new Set(this.value)
      const known = new Map(this.results.map((r) => [r.name, r]))
      return [
        ...this.value.map((name) => known.get(name) || { name }),
        ...this.results.filter((r) => !selectedNames.has(r.name)),
      ]
    },

    noDataText() {
      const query = (this.search || '').trim()
      if (query.length < SEARCH_MIN_LENGTH) {
        return `Type at least ${SEARCH_MIN_LENGTH} characters`
      }
      if (this.loading) return 'Searching...'
      return this.failed
        ? 'Suggestions are unavailable'
        : `No matching ${this.label.toLowerCase()}`
    },

    hint() {
      const text = (this.search || '').trim()
      if (!text) return ''
      return this.value.length > 0
        ? 'Typed text is ignored while items are selected'
        : `Apply to match ${this.label.toLowerCase()} containing "${text}"`
    },

    menuProps() {
      return {
        maxHeight: this.$vuetify.breakpoint.mobile ? 220 : 300,
        closeOnContentClick: false,
      }
    },

    visibleChips() {
      return this.$vuetify.breakpoint.mobile ? 1 : 2
    },
  },

  watch: {
    // Also reacts when the parent restores the text, not only on typing.
    search(value) {
      this.onSearch(value)
    },
  },

  beforeDestroy() {
    clearTimeout(this.timer)
  },

  methods: {
    onSearch(value) {
      clearTimeout(this.timer)
      const query = (value || '').trim()

      // Bumping the id invalidates any request still in flight.
      if (query.length < SEARCH_MIN_LENGTH) {
        this.requestId++
        this.results = []
        this.loading = false
        this.failed = false
        return
      }

      this.loading = true
      this.timer = setTimeout(() => this.loadSuggestions(query), SEARCH_DELAY)
    },

    async loadSuggestions(query) {
      const requestId = ++this.requestId
      try {
        const results = await this.$store.dispatch(
          'saleapp/products/fetchProductSuggestions',
          { field: this.field, query }
        )
        if (requestId !== this.requestId) return

        this.failed = false
        this.results = results
          .filter((r) => r && r.name)
          .map((r) => ({
            name: String(r.name),
            products: Number(r.products) || 0,
          }))
      } catch (error) {
        if (requestId === this.requestId) {
          this.failed = true
          this.results = []
        }
      } finally {
        if (requestId === this.requestId) this.loading = false
      }
    },

    remove(name) {
      this.$emit(
        'input',
        this.value.filter((text) => text !== name)
      )
    },
  },
}
</script>

<style scoped>
.suggest-chip-text {
  max-width: 140px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
