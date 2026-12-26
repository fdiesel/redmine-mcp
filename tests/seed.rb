# Fills an empty Redmine for tests/test_live.py and prints the API keys it uses.
Setting.rest_api_enabled = '1'
Setting.text_formatting = 'common_mark'
ActionMailer::Base.perform_deliveries = false
statuses = [['New', false], ['In Progress', false], ['Complete', true], ['Confirmed', true], ['In Review', false]]
           .map { |n, c| IssueStatus.create!(name: n, is_closed: c) }
trackers = %w[Requirement Task].map { |n| Tracker.create!(name: n, default_status: statuses[0]) }
bug = Tracker.create!(name: 'Bug', default_status: statuses[0], core_fields: Tracker::CORE_FIELDS - %w[priority_id description due_date])
%w[Low Normal High].each { |n| IssuePriority.create!(name: n, is_default: n == 'Normal') }
%w[Development Consulting].each { |n| TimeEntryActivity.create!(name: n, active: true) }
dev_role = Role.create!(name: 'Dev', permissions: Role.new.setable_permissions.map(&:name), assignable: true)
bot_role = Role.create!(name: 'Bot', permissions: %i[view_issues edit_issues add_issue_notes log_time view_time_entries])
helper_role = Role.create!(name: 'Helper', permissions: %i[view_issues add_issues edit_own_issues add_issue_notes log_time view_time_entries])
[dev_role, bot_role, helper_role].product(trackers, statuses, statuses).each do |role, tracker, from, to|
  next if from == to || (from.name == 'New' && to.name == 'Confirmed')
  WorkflowTransition.create!(tracker_id: tracker.id, role_id: role.id, old_status_id: from.id, new_status_id: to.id)
end
IssueCustomField.create!(name: 'Reported date', field_format: 'date', is_for_all: true, is_filter: true, trackers: trackers)
[['Billable', '1'], ['Invoiced', '0']].each do |name, default|
  TimeEntryCustomField.create!(name: name, field_format: 'bool', is_required: true, default_value: default, visible: false, roles: [dev_role])
end
TimeEntryCustomField.create!(name: 'Start Time', field_format: 'string', visible: true)
TimeEntryCustomField.create!(name: 'Kind', field_format: 'list', possible_values: %w[Remote Onsite], visible: true)
IssueCustomField.create!(name: 'Internal', field_format: 'string', is_for_all: true, visible: false, roles: [dev_role], trackers: trackers)
def account(login, first, last)
  user = User.new(firstname: first, lastname: last, mail: "#{login}@example.com", language: 'en')
  user.login = login
  user.password = user.password_confirmation = SecureRandom.hex(12)
  user.save!
  user
end
dev = account('dev', 'Test', 'Dev')
bot = account('bot', 'Shared', 'Bot')
helper = account('helper', 'Own', 'Helper')
demo = Project.create!(name: 'Demo Project', identifier: 'demo', is_public: false, trackers: trackers + [bug], enabled_module_names: %w[issue_tracking wiki time_tracking])
bare = Project.create!(name: 'Bare', identifier: 'bare', is_public: false, trackers: trackers, enabled_module_names: %w[issue_tracking])
Member.create!(principal: dev, project: demo, roles: [dev_role])
Member.create!(principal: dev, project: bare, roles: [dev_role])
Member.create!(principal: bot, project: demo, roles: [bot_role])
Member.create!(principal: helper, project: demo, roles: [helper_role])
30.times do |i|
  issue = Issue.new(project: demo, tracker: trackers[i % 2], author: dev, assigned_to: dev, subject: "Seed #{i}", description: 'Text ' * 50, priority: IssuePriority.find_by_name('Normal'))
  issue.status = i < 20 ? statuses[2] : statuses[i % 2]
  issue.save!
end
# Lets the accounts see which custom fields a time entry has.
TimeEntry.create!(project: demo, user: dev, author: dev, hours: 1, spent_on: Date.new(2020, 1, 1), activity: TimeEntryActivity.first)
puts "DEV_KEY=#{dev.api_key} BOT_KEY=#{bot.api_key} HELPER_KEY=#{helper.api_key} DEV_ID=#{dev.id}"
